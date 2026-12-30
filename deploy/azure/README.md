# Azure deployment (12-month free tier, no Docker)

This deploys the backend directly on an Azure `B2ats v2` Linux VM (1 GB RAM, x86_64)
with `systemd` + Caddy, using the free Azure PostgreSQL Flexible `B1ms` server.
The frontend is a static Vite build on Cloudflare Pages. **No container service is used.**

## Architecture

```text
app.yourdomain.com  ->  Cloudflare Pages (static Vite build, free)
api.yourdomain.com  ->  Caddy (:443, auto TLS) -> uvicorn 127.0.0.1:8000 (systemd)
                        Azure VM B2ats v2 (1 GB RAM, 2 GB swap)
                        /opt/repomind/app/backend/.data/{chroma,repos,manifests}
                                    |
                                    v
                        Azure PostgreSQL Flexible B1ms (free, 32 GB, sslmode=require)
[optional] nightly backup -> Cloudflare R2 (free 10 GB)
```

## 1. Azure resources (new free account)

1. Sign up for an Azure free account.
   - **Within 30 days, upgrade to Pay-as-you-go** to keep the 12-month free service allowances.
     The $200 signup credit covers small incidental charges (notably public IPv4, which
     Azure bills separately). Set a budget alert.
2. Resource group: `rg-repomind-prod`.
3. **Virtual machine**: `B2ats v2` (AMD x86_64, 2 vCPU, 1 GB RAM), Ubuntu 24.04 LTS,
   ~32 GB OS disk, region where both `B2ats v2` and PostgreSQL `B1ms` are offered.
   Authenticate with SSH key. Open ports 22 (your IP only), 80, 443.
4. **PostgreSQL Flexible Server**: Burstable `B1ms` (1 vCore, 2 GB RAM),
   PostgreSQL 16, 32 GB storage, backups within the free 100% allowance.
   Enable SSL; allow the VM's public outbound IP through the firewall (or use a VNet).
   Create database `repomind`.
5. Check `Free services` in the Azure portal: VM compute and PostgreSQL B1ms/storage
   should be counted within the 750 h/mo and 32 GB allowances.

## 2. DNS (Cloudflare)

- `app.yourdomain.com` -> Cloudflare Pages (CNAME provided by Pages).
- `api.yourdomain.com` -> A record to the VM's public IP (DNS-only/grey cloud is
  simplest with Caddy auto-TLS; if you enable the Cloudflare proxy, set
  `CLIENT_IP_HEADER=cf-connecting-ip` and allow Cloudflare TLS/origin settings).

## 3. VM setup (no Docker)

Run as a non-root user with sudo. Files from `deploy/azure/` are referenced below.

```bash
sudo apt update && sudo apt install -y python3.11 python3.11-venv python3-pip git caddy

# 2 GB swap is important on a 1 GB VM during indexing.
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

sudo useradd --system --home-dir /opt/repomind --shell /usr/sbin/nologin repomind
sudo mkdir -p /opt/repomind
sudo chown -R $USER:repomind /opt/repomind
git clone <your-repo-url> /opt/repomind/app
sudo chown -R repomind:repomind /opt/repomind/app

cd /opt/repomind/app/backend
python3.11 -m venv /opt/repomind/venv
/opt/repomind/venv/bin/pip install -U pip
/opt/repomind/venv/bin/pip install -r requirements-prod.txt
```

Install the bundled `systemd` unit (paths already match `/opt/repomind/app` and
`/opt/repomind/venv`):

```bash
sudo cp deploy/azure/repomind.service /etc/systemd/system/repomind.service
sudo vi /opt/repomind/app/backend/.env   # fill in prod values (see section 5)
sudo chown repomind:repomind /opt/repomind/app/backend/.env
sudo chmod 600 /opt/repomind/app/backend/.env
sudo systemctl daemon-reload
sudo systemctl enable --now repomind
```

Caddy TLS:

```bash
sudo cp deploy/azure/Caddyfile /etc/caddy/Caddyfile
sudo sed -i 's/api.example.com/api.yourdomain.com/' /etc/caddy/Caddyfile
sudo systemctl enable --now caddy
sudo systemctl reload caddy
```

Check:

```bash
curl -fsS https://api.yourdomain.com/health
journalctl -u repomind -f
```

## 4. Frontend (Cloudflare Pages)

- Project root: `frontend`; build command: `npm ci && npm run build`; output: `dist`.
- Environment variable: `VITE_API_URL=https://api.yourdomain.com`.
- Custom domain: `app.yourdomain.com`.
- CORS on the backend uses `FRONTEND_URL` exactly (`https://app.yourdomain.com`).

## 5. Backend production `.env`

```env
ENVIRONMENT=production
DATABASE_URL=postgresql+psycopg2://<user>:<pass>@<azure-pg-host>:5432/repomind?sslmode=require
SECRET_KEY=<python -c "import secrets; print(secrets.token_hex(32))">
FRONTEND_URL=https://app.yourdomain.com
BACKEND_PUBLIC_URL=https://api.yourdomain.com

# Optional OAuth sign-in (register redirect URIs in Google/GitHub consoles:
# https://api.yourdomain.com/api/v1/auth/google/callback and .../github/callback).
# GitHub OAuth Apps allow one callback URL each — use separate prod/dev apps.
# Users can opt into private-repo access with GitHub; tokens are stored encrypted
# using a key derived from SECRET_KEY (rotating SECRET_KEY invalidates them).
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GITHUB_CLIENT_ID=
GITHUB_CLIENT_SECRET=

# Caddy terminates TLS directly and sets X-Real-IP via header_up in Caddyfile.
# (Do not use client-forgeable X-Forwarded-For.) If Cloudflare proxies the API
# instead, set cf-connecting-ip.
CLIENT_IP_HEADER=x-real-ip

CHAT_ENABLED=false
EMBEDDING_BACKEND=gemini
GEMINI_API_KEY=<key>
GROQ_API_KEY=<key>   # only when enabling chat

RATE_LIMIT_ENABLED=true
CHROMA_STORAGE_DIR=/opt/repomind/app/backend/.data/chroma
REPO_STORAGE_DIR=/opt/repomind/app/backend/.data/repos
MANIFEST_STORAGE_DIR=/opt/repomind/app/backend/.data/manifests
```

`CHAT_ENABLED=false` returns 503 on the LLM ask/stream endpoints until evals pass.
Run migrations on deploy from `backend`: `cd /opt/repomind/app/backend && PYTHONPATH=. /opt/repomind/venv/bin/alembic upgrade head`.

## 6. Key constraints and checks

- **Do not install `sentence-transformers`/`torch` in prod** (`requirements-prod.txt`
  omits them; `EMBEDDING_BACKEND=gemini` is required). Swap is on as a safety net.
- **One uvicorn worker**: the rate limiter and pending OAuth state are in-process/per-worker memory.
- **Migrations before restart**: run `alembic upgrade head` after pulling new code and before `systemctl restart repomind` (new columns on `users` are required by the updated code, and `create_all` does not alter existing tables).
- **Background indexing** now opens its own DB session (no request-scoped session leak).
- **Disk**: monitor `/opt/repomind/app/backend/.data/{repos,chroma}`; delete a repo to
  clean up its checkout and Chroma collection.
- **Backups**: export Postgres (`pg_dump`) and optionally tar `.data/chroma` to R2
  (free 10 GB) nightly.
- **12-month cliff**: the free VM/DB offers end after 12 months; migrate to another
  free host (GCP e2-micro + Neon) or accept pay-as-you-go (~$16+/mo).
