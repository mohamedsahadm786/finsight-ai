#!/usr/bin/env bash
# =====================================================================
# FinSight AI — keep the app pointed at this server's CURRENT public IP.
#
# Without an Elastic IP the server gets a new public address every time it
# is started. This script runs at every boot (systemd unit
# finsight-public-ip.service) and:
#   - saves the new address in .env (FRONTEND_URL, PUBLIC_HOST) and
#     deploy/aws.env (PUBLIC_IP), so links in emails and Grafana are right
#     and later server_deploy.sh runs use it
#   - restarts the containers that read it, then nginx
#
# Install once (also runs it right away):
#   sudo bash /opt/finsight-ai/deploy/refresh_public_ip.sh --install
# Check the last run:
#   sudo journalctl -u finsight-public-ip --no-pager | tail -20
# =====================================================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT="finsight-public-ip"

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo: sudo bash $0 $*"; exit 1; }

if [ "${1:-}" = "--install" ]; then
  cat > "/etc/systemd/system/${UNIT}.service" <<EOF
[Unit]
Description=FinSight AI: point the app at this server's current public IP
After=docker.service network-online.target
Wants=docker.service network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash ${APP_DIR}/deploy/refresh_public_ip.sh
RemainAfterExit=yes
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable "${UNIT}.service" >/dev/null 2>&1
  echo "✓ installed: runs at every boot"
fi

public_ip() {
  local token ip
  for _ in $(seq 1 24); do
    token="$(curl -fsS -m 3 -X PUT http://169.254.169.254/latest/api/token \
               -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' 2>/dev/null || true)"
    ip="$(curl -fsS -m 3 -H "X-aws-ec2-metadata-token: $token" \
               http://169.254.169.254/latest/meta-data/public-ipv4 2>/dev/null || true)"
    if [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then echo "$ip"; return 0; fi
    sleep 5
  done
  return 1
}

set_kv() {  # set_kv FILE KEY VALUE
  if grep -q "^$2=" "$1" 2>/dev/null; then
    sed -i "s|^$2=.*|$2=$3|" "$1"
  else
    printf '%s=%s\n' "$2" "$3" >> "$1"
  fi
}

cd "$APP_DIR"
if [ ! -f .env ]; then
  echo "No .env yet (app not deployed): nothing to do."
  exit 0
fi

IP="$(public_ip)" || {
  echo "ERROR: this server has no public IPv4 address."
  echo "Fix: EC2 -> Instances -> this server -> Networking tab -> network interface ->"
  echo "     Actions -> Manage IP addresses -> enable Auto-assign public IP -> Save, then Stop + Start."
  exit 1
}

OLD="$(grep '^PUBLIC_HOST=' .env | cut -d= -f2- || true)"
[ -f deploy/aws.env ] && set_kv deploy/aws.env PUBLIC_IP "$IP"

if [ "$OLD" != "$IP" ]; then
  set_kv .env PUBLIC_HOST "$IP"
  set_kv .env FRONTEND_URL "http://$IP"
  echo "Address changed: ${OLD:-none} -> $IP; restarting the containers that use it"
  docker compose up -d --no-build >/dev/null 2>&1 || docker compose up -d --no-build
else
  echo "Address unchanged: $IP"
fi

# nginx looks up the API container only when it starts, so restart it once the API is healthy
for _ in $(seq 1 60); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' finsight-api 2>/dev/null || true)" = "healthy" ] && break
  sleep 5
done
docker restart finsight-nginx >/dev/null 2>&1 || true

echo "FinSight AI is at: http://$IP/"
