#!/usr/bin/env bash
# =====================================================================
# FinSight AI — SERVER DEPLOY. Run on the EC2 instance made by aws_setup.sh:
#
#   sudo bash /opt/finsight-ai/deploy/server_deploy.sh
#
# What it does (safe to re-run; finished steps are skipped or refreshed):
#   1. Writes .env (asks for your AI key + superadmin login; generates secrets)
#   2. Gets the trained models (FinBERT x2, XGBoost) from S3, or from the
#      project's Google Drive folder the first time (then backs them up to S3)
#   3. Builds the React frontend
#   4. Builds the backend image and starts all containers
#   5. Creates the database tables, seeds model settings, creates the superadmin
#   6. Downloads + checks every model (embeddings, re-ranker, BM25, FinBERT,
#      XGBoost) and test-calls the LLMs
#
# Options:
#   --update        git pull this branch first, then rebuild and restart
#   --update-key    ask for the AI key again (keeps everything else)
#   --reset-admin   ask for the superadmin email/password again
#   --frontend-only only rebuild the website (step 3)
#   --skip-checks   skip step 6
# =====================================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"

# Google Drive folder with the trained models (shared as "Anyone with the link")
MODELS_DRIVE_FOLDER_ID="${MODELS_DRIVE_FOLDER_ID:-1oAcDIFRzdw3Qt5Vqsv4J-8DxRIv19koz}"
MODELS_S3_PREFIX="model-artifacts"

UPDATE=false; UPDATE_KEY=false; RESET_ADMIN=false; FRONTEND_ONLY=false; SKIP_CHECKS=false
for arg in "$@"; do
  case "$arg" in
    --update) UPDATE=true ;;
    --update-key) UPDATE_KEY=true ;;
    --reset-admin) RESET_ADMIN=true ;;
    --frontend-only) FRONTEND_ONLY=true ;;
    --skip-checks) SKIP_CHECKS=true ;;
    *) echo "Unknown option: $arg"; exit 1 ;;
  esac
done

say()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
ok()   { printf '    \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '    \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '\n\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Please run with sudo:  sudo bash $0"

if [ ! -f /var/log/finsight-bootstrap.done ]; then
  die "First-boot setup hasn't finished yet. Wait a minute and try again.
   Progress:  sudo tail -f /var/log/finsight-bootstrap.log"
fi
[ -f deploy/aws.env ] || die "deploy/aws.env is missing (it is written by the instance's first-boot setup)."
# shellcheck source=/dev/null
source deploy/aws.env
: "${REGION:?}" "${DOCS_BUCKET:?}" "${PUBLIC_IP:?}"
export AWS_DEFAULT_REGION="$REGION" AWS_REGION="$REGION" AWS_PAGER=""
docker compose version >/dev/null 2>&1 || die "Docker Compose is not installed. See /var/log/finsight-bootstrap.log"

if $UPDATE; then
  say "Updating the code (git pull)"
  git pull --ff-only
  ok "now at $(git log -1 --format='%h %s')"
fi

# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------
# Read a secret without echoing it. Usage: ask_secret VAR "Prompt" [required]
ask_secret() {
  local __var="$1" __prompt="$2" __required="${3:-}" __val=""
  while true; do
    read -r -s -p "    $__prompt: " __val; echo
    if [ -n "$__val" ] || [ -z "$__required" ]; then break; fi
    echo "    (required)"
  done
  printf -v "$__var" '%s' "$__val"
}

# Set KEY=VALUE in .env (replace or append)
set_env() {
  local key="$1" value="$2"
  if grep -q "^${key}=" .env 2>/dev/null; then
    local tmp; tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' .env > "$tmp"
    cat "$tmp" > .env; rm -f "$tmp"
  else
    printf '%s=%s\n' "$key" "$value" >> .env
  fi
}

# Ask for the AI key, check it with a real call, store it in AI_KEY
ask_ai_key() {
  local code body chat_url model auth_url
  while true; do
    ask_secret AI_KEY "AI key — OpenRouter (sk-or-...) or OpenAI (sk-...)" required
    AI_KEY="$(printf '%s' "$AI_KEY" | tr -d '[:space:]')"
    if [[ ! "$AI_KEY" =~ ^[A-Za-z0-9_-]+$ ]]; then
      warn "that key has unexpected characters; please paste it again"; continue
    fi
    echo "    received ${#AI_KEY} characters, starting with ${AI_KEY:0:8}..."
    if [[ "$AI_KEY" == sk-or-* ]]; then
      chat_url="https://openrouter.ai/api/v1/chat/completions"; model="meta-llama/llama-3.1-8b-instruct"
      auth_url="https://openrouter.ai/api/v1/key"
    else
      chat_url="https://api.openai.com/v1/chat/completions"; model="gpt-4o-mini"
      auth_url="https://api.openai.com/v1/models"
    fi
    code="$(curl -s -o /dev/null -w '%{http_code}' "$auth_url" -H "Authorization: Bearer ${AI_KEY}" || echo 000)"
    if [ "$code" != "200" ]; then
      warn "the provider rejected that key (HTTP $code)."
    else
      body="$(curl -s -w '\n%{http_code}' "$chat_url" \
        -H "Authorization: Bearer ${AI_KEY}" -H "Content-Type: application/json" \
        -d "{\"model\":\"${model}\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply with OK\"}],\"max_tokens\":5}" || echo 000)"
      code="${body##*$'\n'}"
      if [ "$code" = "200" ]; then
        ok "key works — test call to ${model} succeeded"
        return 0
      fi
      warn "test call to ${model} failed (HTTP $code): $(printf '%s' "${body%$'\n'*}" | head -c 200)"
      [ "$code" = "402" ] && warn "HTTP 402 usually means the account has no credit left."
    fi
    read -r -p "    Try a different key? (Y/n) " again
    [[ "$again" =~ ^[Nn]$ ]] && { warn "continuing with this key; AI steps will fall back to sample output until it works"; return 0; }
  done
}

ask_admin() {
  echo "    This is your login for the Superadmin page (http://${PUBLIC_IP}/superadmin-login)."
  while true; do
    read -r -p "    Superadmin email: " SA_EMAIL
    SA_EMAIL="$(printf '%s' "$SA_EMAIL" | tr -d '[:space:]')"
    [[ "$SA_EMAIL" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] && break
    echo "    That doesn't look like an email address, try again."
  done
  while true; do
    ask_secret SA_PASSWORD "Superadmin password (8+ characters)" required
    if [ "${#SA_PASSWORD}" -lt 8 ]; then echo "    Too short, try again."; continue; fi
    ask_secret SA_PASSWORD2 "Type it again" required
    [ "$SA_PASSWORD" = "$SA_PASSWORD2" ] && break
    echo "    They didn't match, try again."
  done
  ok "superadmin login noted for $SA_EMAIL"
}

models_present() {
  [ -s models/credit_risk_model.pkl ] && [ -s models/medians.json ] && [ -s models/tier_thresholds.json ] \
    && [ -s models/finbert-sentiment/config.json ] && [ -s models/finbert-breach/config.json ] \
    && { [ -s models/finbert-sentiment/model.safetensors ] || [ -s models/finbert-sentiment/pytorch_model.bin ]; } \
    && { [ -s models/finbert-breach/model.safetensors ] || [ -s models/finbert-breach/pytorch_model.bin ]; }
}

build_frontend() {
  say "3/6  Building the React frontend"
  docker run --rm -v "$APP_DIR/frontend:/app" -w /app node:22-alpine \
    sh -c "npm ci --no-audit --no-fund --loglevel=error && npm run build" \
    || die "Frontend build failed (see above)."
  [ -s frontend/dist/index.html ] || die "Frontend build produced no index.html"
  ok "website built into frontend/dist (nginx serves it directly)"
}

if $FRONTEND_ONLY; then
  build_frontend
  echo; ok "Done. Refresh http://${PUBLIC_IP}/ in your browser."
  exit 0
fi

# ---------------------------------------------------------------------
# 1. .env
# ---------------------------------------------------------------------
say "1/6  Settings (.env)"
NEED_ADMIN=false
if [ ! -f .env ]; then
  echo "    Paste/type below. Nothing is shown while you type secrets — that's expected."
  echo
  ask_ai_key
  ask_admin; NEED_ADMIN=true
  echo
  echo "    Optional: a Gmail address + Gmail App Password, used to send password-reset"
  echo "    and invitation emails. Press Enter to skip (everything else still works)."
  read -r -p "    Gmail address (optional): " MAIL_USER
  MAIL_USER="$(printf '%s' "$MAIL_USER" | tr -d '[:space:]')"
  MAIL_PASS=""
  if [ -n "$MAIL_USER" ]; then
    ask_secret MAIL_PASS "Gmail App Password (16 letters)"
    MAIL_PASS="$(printf '%s' "$MAIL_PASS" | tr -d '[:space:]')"
  fi

  umask 077
  cat > .env <<EOF
# Written by deploy/server_deploy.sh on $(date -u +%Y-%m-%dT%H:%MZ). Keep private.
APP_ENV=production
SECRET_KEY=$(openssl rand -hex 32)
FRONTEND_URL=http://${PUBLIC_IP}
PUBLIC_HOST=${PUBLIC_IP}

# Real models on the server; Llama runs through the API (no GPU here)
USE_REAL_LLAMA=true
LLAMA_BACKEND=api
OPENAI_API_KEY=${AI_KEY}
# Optional model overrides (empty = defaults: Llama 3.1 8B + gpt-4o-mini)
LLM_LLAMA_MODEL=
LLM_REPORT_MODEL=
LLM_FAST_MODEL=
EMBEDDING_MODEL=philschmid/bge-base-financial-matryoshka
RAGAS_ENABLED=true

POSTGRES_DB=finsight
POSTGRES_USER=finsight_user
POSTGRES_PASSWORD=$(openssl rand -hex 24)

# PDFs go to this S3 bucket through the server's IAM role (no keys)
S3_BUCKET=${DOCS_BUCKET}
AWS_REGION=${REGION}

MAIL_USERNAME=${MAIL_USER}
MAIL_PASSWORD=${MAIL_PASS}
MAIL_FROM=${MAIL_USER:-noreply@finsight.ai}
MAIL_SERVER=smtp.gmail.com
MAIL_PORT=587

# Grafana (/grafana) and Flower (/flower) login: admin / this password
MONITOR_PASSWORD=$(openssl rand -hex 12)
GUNICORN_WORKERS=1
# Served behind nginx at /api (makes /api/docs work)
API_ROOT_PATH=/api
EOF
  umask 022
  ok ".env written (readable by root only)"
else
  ok "using the existing .env"
  if $UPDATE_KEY; then ask_ai_key; set_env OPENAI_API_KEY "$AI_KEY"; ok "AI key updated"; fi
  if $RESET_ADMIN; then ask_admin; NEED_ADMIN=true; fi
fi
chmod 600 .env

# ---------------------------------------------------------------------
# 2. Trained models
# ---------------------------------------------------------------------
say "2/6  Trained models (FinBERT x2, XGBoost)"
mkdir -p models
if models_present; then
  ok "already in models/"
else
  if aws s3 ls "s3://${DOCS_BUCKET}/${MODELS_S3_PREFIX}/credit_risk_model.pkl" >/dev/null 2>&1; then
    echo "    copying from s3://${DOCS_BUCKET}/${MODELS_S3_PREFIX}/ ..."
    aws s3 sync "s3://${DOCS_BUCKET}/${MODELS_S3_PREFIX}/" models/ --only-show-errors || warn "S3 copy had errors"
  fi
  if ! models_present; then
    echo "    downloading from Google Drive (about 1 GB, a few minutes)..."
    docker run --rm -v "$APP_DIR/models:/out" -v "$APP_DIR/deploy/fetch_models.py:/fetch_models.py:ro" \
      python:3.11-slim sh -c "pip install -q --root-user-action=ignore gdown==5.2.0 && python /fetch_models.py ${MODELS_DRIVE_FOLDER_ID} /out" \
      || warn "Google Drive download reported a problem"
    if models_present; then
      echo "    backing them up to S3 so future deploys don't need Google Drive..."
      if aws s3 sync models/ "s3://${DOCS_BUCKET}/${MODELS_S3_PREFIX}/" --only-show-errors \
           --exclude ".gitkeep" --exclude "llama-finance-adapter/*" --exclude "*.gguf"; then
        ok "backed up to s3://${DOCS_BUCKET}/${MODELS_S3_PREFIX}/"
      else
        warn "S3 backup failed (not critical)"
      fi
    fi
  fi
  models_present || die "Model files are still missing. Make sure the Google Drive 'models' folder is
   shared as 'Anyone with the link', then re-run this script. (Or upload the files to
   s3://${DOCS_BUCKET}/${MODELS_S3_PREFIX}/ with the same folder layout.)"
  ok "models ready"
fi
chmod -R a+rX models

# ---------------------------------------------------------------------
# 3. Frontend
# ---------------------------------------------------------------------
build_frontend

# ---------------------------------------------------------------------
# 4. Backend image + containers
# ---------------------------------------------------------------------
say "4/6  Building the backend image and starting the containers"
echo "    First build takes ~10-15 minutes (PyTorch, transformers, spaCy). Later builds are quick."
docker compose build fastapi
docker compose up -d --remove-orphans
ok "containers started"

echo "    waiting for the API to report healthy..."
healthy=false
for _ in $(seq 1 60); do
  if [ "$(docker inspect -f '{{.State.Health.Status}}' finsight-api 2>/dev/null)" = "healthy" ]; then
    healthy=true; break
  fi
  sleep 5
done
if ! $healthy; then
  docker compose ps
  docker compose logs --tail 80 fastapi
  die "The API didn't become healthy. The logs above usually say why."
fi
ok "API healthy"
# nginx starts once the API is healthy; make sure it's up (and picks up new files)
docker compose up -d nginx >/dev/null 2>&1 || true

# ---------------------------------------------------------------------
# 5. Database
# ---------------------------------------------------------------------
say "5/6  Database tables, model settings, superadmin"
docker exec finsight-api alembic -c backend/alembic.ini upgrade head 2>&1 | grep -vE "^INFO  \[alembic.runtime" || true
docker exec finsight-api alembic -c backend/alembic.ini current 2>/dev/null | grep -q "(head)" \
  || die "Database migrations did not finish. Check: sudo docker compose logs fastapi"
ok "tables are up to date"
docker exec finsight-api python scripts/seed_llm_config.py | sed 's/^/    /'

if $NEED_ADMIN; then
  SUPERADMIN_EMAIL="$SA_EMAIL" SUPERADMIN_PASSWORD="$SA_PASSWORD" \
    docker exec -e SUPERADMIN_EMAIL -e SUPERADMIN_PASSWORD finsight-api python scripts/create_superadmin.py | sed 's/^/    /'
  unset SA_PASSWORD SA_PASSWORD2
else
  ok "superadmin unchanged (re-run with --reset-admin to change it)"
fi

# ---------------------------------------------------------------------
# 6. Model + service checks
# ---------------------------------------------------------------------
if ! $SKIP_CHECKS; then
  say "6/6  Downloading and checking every model (first run: ~2-4 minutes)"
  if docker exec finsight-api python scripts/warm_models.py; then
    ok "all checks passed"
  else
    warn "some checks failed (see ✗ above). The app still runs; failed parts use fallbacks."
  fi
fi

if curl -fsS -o /dev/null "http://127.0.0.1/"; then ok "website responds on port 80"
else warn "website did not respond on port 80"; fi
if curl -fsS "http://127.0.0.1/api/health" | grep -q healthy; then ok "API responds through nginx"
else warn "API did not respond through nginx"; fi

cat <<EOF

=====================================================================
 FinSight AI is deployed.
=====================================================================
 Website      : http://${PUBLIC_IP}/
 Superadmin   : http://${PUBLIC_IP}/superadmin-login
 Sign up      : http://${PUBLIC_IP}/register   (creates a company + admin)
 API docs     : http://${PUBLIC_IP}/api/docs
 Grafana      : http://${PUBLIC_IP}/grafana/   (user: admin)
 Flower       : http://${PUBLIC_IP}/flower/    (user: admin)
   Monitoring password:  sudo grep MONITOR_PASSWORD ${APP_DIR}/.env

 Logs         : cd ${APP_DIR} && sudo docker compose logs -f fastapi celery_worker
 Update code  : sudo bash ${APP_DIR}/deploy/server_deploy.sh --update
=====================================================================
EOF
