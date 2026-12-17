# RestroMind AI — AWS EC2 Production Deployment Guide

This guide documents the verified production deployment of **RestroMind AI** (LangGraph Multi-Agent Analytics Chatbot + PostgreSQL 18 + Matplotlib/ReportLab PDF Reporting + Telegram Long Polling) on AWS EC2.

---

## 1. Verified Infrastructure & Environment Overview

| Component | Verified Value |
|---|---|
| Hosting Platform | AWS EC2 (`i-0135603f1a4165254`) |
| Instance Type | `t3a.medium` (x86_64, ~3.9 GiB RAM) |
| Availability Zone | `ap-southeast-2a` *(note: verify console region/volume if expanding storage)* |
| Operating System | Ubuntu 26.04.1 LTS (kernel `7.0.0-1021-aws`) |
| Python Runtime | Python `3.14.4` (`/opt/restromind-ai/.venv`) |
| PostgreSQL Engine | PostgreSQL `18.7` (`18/main`), bound strictly to `127.0.0.1:5432` |
| Application Root | `/opt/restromind-ai` |
| Runtime Storage | `/var/lib/restromind/checkpoints` & `/var/lib/restromind/reports` |
| Service User | `restromind` (non-root system account, `/usr/sbin/nologin`) |
| Service Unit | `restromind-telegram.service` |
| Host Firewall (`ufw`) | Enabled — inbound `OpenSSH` (`22/tcp`) only |
| Security Group | `launch-wizard-1` — restrict inbound `22/tcp` strictly to administrator IP; **never** expose `5432/tcp` |

> [!IMPORTANT]
> Check the EBS root volume size (`8G` observed on `xvda` during deployment vs planned `30 GB`) in AWS EC2 Console if longer-term report/checkpoint retention grows. No paid AWS RDS, NAT Gateway, ALB, Redis, or Elasticache resources were provisioned.

---

## 2. Database Backup & Migration Procedure (`pg_dump` -> `pg_restore`)

### Local Source Backup
Create a consistent PostgreSQL custom-format archive outside the Git repository (`~/.restromind_backups/`, mode `0700`):

```bash
pg_dump -h 127.0.0.1 -p 5434 -U postgres -d restromind_dev \
  -Fc --no-owner --no-acl -f ~/.restromind_backups/restromind_dev_backup.dump
chmod 600 ~/.restromind_backups/restromind_dev_backup.dump
```

Transfer securely to EC2 and clean `/tmp` after restoration:

```bash
scp -i ~/Downloads/RestroMind-AI-Production.pem \
  ~/.restromind_backups/restromind_dev_backup.dump ubuntu@3.107.210.74:/tmp/
```

### Cloud Restoration & Role Separation
1. Install PostgreSQL 18 on EC2:
   ```bash
   sudo apt-get update && sudo apt-get install -y postgresql postgresql-client python3-venv python3-dev libpq-dev fonts-dejavu-core
   ```
2. Create three non-superuser, non-bypassrls roles (`restromind_owner`, `restromind_auth`, `restromind_ro`) and create `restromind_dev` owned by `restromind_owner`.
3. Restore cleanly without ownership drift:
   ```bash
   pg_restore -h 127.0.0.1 -p 5432 -U restromind_owner -d restromind_dev \
     --no-owner --no-acl --exit-on-error /tmp/restromind_dev_backup.dump
   rm -f /tmp/restromind_dev_backup.dump
   ```
4. Apply least-privilege grants per `deploy/postgres/setup_roles_template.sql`:
   - `restromind_owner`: Owns schema/tables for Alembic/maintenance only; **not used at runtime**.
   - `restromind_auth` (`DATABASE_URL`): `SELECT (id, tenant_code, name, base_currency, is_active) ON tenants` plus schema metadata visibility; zero access to financial tables.
   - `restromind_ro` (`READONLY_DATABASE_URL`): `SELECT` **only** on the 14 query-permitted analytics tables; zero access to `tenants` or `alembic_version`, non-owner (`owns_public_tables = false`), and executed strictly inside `SET TRANSACTION READ ONLY` + `statement_timeout = 10000` + `LIMIT <= 500` + `ROLLBACK`.

---

## 3. Application Deployment Steps

1. Deploy clean repository files (excluding `.env`, `.git`, `.venv`, local Excel/CSV files, logs, and backups) to `/opt/restromind-ai`.
2. Create the service account and persistent runtime directories:
   ```bash
   sudo useradd --system --home /var/lib/restromind --create-home --shell /usr/sbin/nologin restromind
   sudo mkdir -p /var/lib/restromind/checkpoints /var/lib/restromind/reports
   sudo chown -R restromind:restromind /var/lib/restromind
   ```
3. Build the virtual environment:
   ```bash
   sudo python3 -m venv /opt/restromind-ai/.venv
   sudo /opt/restromind-ai/.venv/bin/pip install --no-cache-dir -r /opt/restromind-ai/requirements.txt
   ```
4. Configure `/opt/restromind-ai/.env` (`chmod 600`, `chown restromind:restromind`).

---

## 4. Production Environment Variables (Names Only)

Never commit `.env` or print secret values in terminal logs. Reference template: `deploy/env.production.template`.

- **Runtime Mode**: `APP_ENV`, `ALLOW_DEV_TX_READONLY` (`false` in production)
- **PostgreSQL (Localhost Only)**: `DATABASE_URL`, `READONLY_DATABASE_URL`
- **Gemini Free Tier**: `GEMINI_API_KEY`, `GEMINI_MODEL` (`gemini-3.5-flash-lite`), optional overrides `GEMINI_INTENT_MODEL`, `GEMINI_PLANNER_MODEL`, `GEMINI_SQL_MODEL`, `GEMINI_ANALYST_MODEL`, `GEMINI_ANSWER_MODEL`, `GEMINI_REPORT_MODEL`
- **Telegram Auth & Concurrency**: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`, `TELEGRAM_DEFAULT_TENANT_ID`, `TELEGRAM_MAX_CONCURRENT_REQUESTS`, `TELEGRAM_MAX_DISPLAY_ROWS`
- **Checkpoints & Reports**: `LANGGRAPH_CHECKPOINT_PATH` (`/var/lib/restromind/checkpoints/langgraph_checkpoints.sqlite`), `LANGGRAPH_RECURSION_LIMIT`, `REPORT_OUTPUT_DIR` (`/var/lib/restromind/reports`), `REPORT_AUTO_GENERATION`

---

## 5. `systemd` Service & Operations

Unit file installed at `/etc/systemd/system/restromind-telegram.service` (source in `deploy/systemd/restromind-telegram.service`).

### Service Management Commands
```bash
# Start / stop / restart
sudo systemctl start restromind-telegram
sudo systemctl stop restromind-telegram
sudo systemctl restart restromind-telegram

# Check status and boot enablement
sudo systemctl status restromind-telegram
sudo systemctl is-enabled restromind-telegram
```

### Log Inspection (`journalctl`)
```bash
# Follow live bot logs
sudo journalctl -u restromind-telegram -f

# Inspect last 100 log lines
sudo journalctl -u restromind-telegram -n 100 --no-pager

# Filter errors since today
sudo journalctl -u restromind-telegram --since today -p err..emerg
```

> [!WARNING]
> Only **one** polling instance per `TELEGRAM_BOT_TOKEN` may run at any time. Stop any local laptop bot process (`Ctrl+C`) before starting `restromind-telegram` on EC2, otherwise Telegram returns `409 Conflict`.

---

## 6. Routine Backups & Recovery

### Scheduled / Manual Cloud Database Backup
```bash
sudo -u postgres pg_dump -d restromind_dev -Fc -f /tmp/restromind_cloud_$(date +%F).dump
chmod 600 /tmp/restromind_cloud_*.dump
```

### LangGraph Checkpoints & PDFs
- **Checkpoints**: Persisted in `/var/lib/restromind/checkpoints/langgraph_checkpoints.sqlite` (WAL mode), surviving service restarts cleanly.
- **PDFs**: Written temporarily to `/var/lib/restromind/reports` and automatically deleted after Telegram `send_document` completes.

---

## 7. Security & Firewall Checklist

- PostgreSQL listens **strictly** on `127.0.0.1:5432` (no public DB access).
- Ubuntu `ufw` allows inbound `OpenSSH` (`22/tcp`) only.
- AWS Security Group (`launch-wizard-1`) must restrict inbound `22/tcp` solely to the administrator's current IPv4 CIDR; zero inbound rules for port `5432` or HTTP/webhook ports.
- Application executes SQL exclusively via `SQLAstValidator` (SQLGlot) + `ReadOnlyPostgreSQLExecutor` (`restromind_ro`, `enforce_separate_role=True`, `statement_timeout = 10000`, `LIMIT <= 500`).
- `/opt/restromind-ai/.env` has permissions `600` (`restromind:restromind`) and `.env` is excluded by `.gitignore`.

---

## 8. Rollback Instructions

1. Stop the EC2 service cleanly:
   ```bash
   sudo systemctl stop restromind-telegram
   ```
2. To revert code on EC2 to an earlier clean revision, deploy from `main` into `/opt/restromind-ai`, run `pip install -r /opt/restromind-ai/requirements.txt` if requirements changed, and run:
   ```bash
   sudo systemctl restart restromind-telegram
   ```
3. To restore PostgreSQL `restromind_dev` from a prior backup dump:
   ```bash
   sudo systemctl stop restromind-telegram
   sudo -u postgres dropdb --if-exists restromind_dev
   sudo -u postgres createdb -O restromind_owner -E UTF8 -T template0 restromind_dev
   sudo -u postgres pg_restore -d restromind_dev --no-owner --no-acl /tmp/restromind_cloud_YYYY-MM-DD.dump
   # Re-apply role grants from deploy/postgres/setup_roles_template.sql
   sudo systemctl start restromind-telegram
   ```
4. Local repository rollback: switch back with `git checkout main` (branch `feature/aws-production-deployment` remains isolated without altering `main`).
