# Deploying FinSight AI on AWS (free plan)

One EC2 server runs everything in Docker: nginx (website + API proxy), FastAPI,
the Celery worker (6-agent pipeline), PostgreSQL, Redis, Qdrant, Prometheus,
Grafana and Flower. Uploaded PDFs go to a private S3 bucket through the
server's IAM role, so no AWS keys are stored anywhere.

| Piece | Where it runs |
|-------|---------------|
| Website, API, workers, databases, monitoring | EC2 `m7i-flex.large` (2 vCPU, 8 GB + 4 GB swap), Amazon Linux 2023, 30 GB disk |
| Uploaded PDFs, model backup | S3 bucket `finsight-docs-<account-id>` |
| Ratio extraction + chat answers | Llama 3.1 8B Instruct via OpenRouter |
| Report narrative, HyDE, RAGAS judge | `gpt-4o-mini` via OpenRouter (or OpenAI) |
| FinBERT x2, XGBoost, BGE embeddings, cross-encoder, BM25 | on the server (CPU) |

## Why the LLaMA steps use an API here

The fine-tuned LLaMA 3.1 8B + QLoRA path (`LLAMA_BACKEND=local`) needs a GPU
(bitsandbytes 4-bit) and 16 GB+ of RAM. AWS free-plan accounts only allow
instances up to 8 GB with no GPU, so the server uses the same base model,
Llama 3.1 8B Instruct, hosted on OpenRouter (`LLAMA_BACKEND=api`). The local
path is still in the code for a GPU machine.

## Steps

1. **AWS CloudShell** (top bar of the AWS console):

   ```bash
   curl -fsSL https://raw.githubusercontent.com/mohamedsahadm786/finsight-ai/aws-redeploy/deploy/aws_setup.sh -o aws_setup.sh && bash aws_setup.sh
   ```

   Creates the S3 bucket, IAM role, security group (port 80), Elastic IP and the
   EC2 instance. Accounts on AWS's "projects" sign-up are locked to one region
   (UAE: `eu-north-1`, the default here). Use `REGION=... bash aws_setup.sh` otherwise.

2. Wait ~3 minutes, then **EC2 console → Instances → finsight-server → Connect →
   EC2 Instance Connect → Connect**, and run:

   ```bash
   sudo bash /opt/finsight-ai/deploy/server_deploy.sh
   ```

   It asks for:
   - an AI key: OpenRouter (`sk-or-...`, recommended) or OpenAI (`sk-...`)
   - the superadmin email and password you want
   - optionally a Gmail address + App Password for password-reset emails

   Then it downloads the trained models from the project's Google Drive
   `models` folder (it must be shared as "Anyone with the link" for the first
   deploy; a copy is saved to S3 so later deploys don't need Drive), builds
   the frontend and backend, creates the tables, and checks every model.
   The first run takes about 20 minutes.

3. Open `http://<elastic-ip>/`.
   - Sign up at `/register` (creates a company and its admin user)
   - Superadmin: `/superadmin-login`
   - API docs: `/api/docs`
   - Grafana `/grafana/` and Flower `/flower/`: user `admin`, password from
     `sudo grep MONITOR_PASSWORD /opt/finsight-ai/.env`

## Day-to-day

| Task | Command (on the server) |
|------|-------------------------|
| Logs | `cd /opt/finsight-ai && sudo docker compose logs -f fastapi celery_worker` |
| Pull new code + redeploy | `sudo bash /opt/finsight-ai/deploy/server_deploy.sh --update` |
| Change the AI key | `sudo bash /opt/finsight-ai/deploy/server_deploy.sh --update-key` |
| Reset the superadmin login | `sudo bash /opt/finsight-ai/deploy/server_deploy.sh --reset-admin` |
| Rebuild only the website | `sudo bash /opt/finsight-ai/deploy/server_deploy.sh --frontend-only` |

**Save credits:** stop the instance from the EC2 console when you're not
demoing (Instance state → Stop). Everything comes back on Start. While stopped
you still pay for the disk (about $2.50/month).

**No fixed IP:** the Elastic IP was released to save credits, so the server gets
a **new public address on every Start**. After Start, copy it from EC2 →
Instances → select `finsight-server` → **Public IPv4 address**, and open
`http://<that address>/`. A boot-time service (`deploy/refresh_public_ip.sh`,
installed once with `sudo bash /opt/finsight-ai/deploy/refresh_public_ip.sh --install`)
saves the new address in `.env` (email links, Grafana) and restarts what uses it.

**Delete everything:** in CloudShell:

```bash
curl -fsSL https://raw.githubusercontent.com/mohamedsahadm786/finsight-ai/aws-redeploy/deploy/aws_teardown.sh -o aws_teardown.sh && bash aws_teardown.sh
```
