# Voice Story Services

Backend services for the Ravayat Voice Story platform.

This repository contains the API backend and audio-processing services, deployed using Docker Compose.

## 1. Architecture

The project consists of two Docker services:

| Service | Description | Internal Port |
|---|---|---|
| `api` | Main Ravayat REST API | 8000 |
| `audio-ingest` | Audio ingestion and processing | 8000 |

### External dependencies

The application requires the following infrastructure:

| Component | Purpose |
|---|---|
| PostgreSQL | Application database |
| MinIO / S3 | Audio file storage |
| Docker Network | Communication with the main platform |

**Important:** PostgreSQL and MinIO are external dependencies. They are not automatically installed or started by this repository.

## 2. Server Requirements

Recommended server environment:

- Ubuntu 22.04 or 24.04 LTS
- Docker Engine
- Docker Compose V2
- Git
- Python 3 and pip (for host-side migrations and administration)
- Access to PostgreSQL
- Access to MinIO / S3-compatible storage

## 3. Install Docker on Ubuntu

Update the server:

```bash
sudo apt update
sudo apt upgrade -y
```

Install required packages:

```bash
sudo apt install -y \
    ca-certificates \
    curl \
    git \
    python3 \
    python3-pip \
    python3-venv
```

Install Docker using the official installation script:

```bash
curl -fsSL https://get.docker.com -o get-docker.sh
sudo sh get-docker.sh
```

Verify Docker:

```bash
sudo docker --version
```

Verify Docker Compose:

```bash
sudo docker compose version
```

Test Docker:

```bash
sudo docker run hello-world
```

## 4. Clone the Repository

Clone the project:

```bash
cd /opt

sudo git clone \
    https://github.com/neji78/voice-story-services.git

cd voice-story-services
```

Verify the project structure:

```bash
ls -la
```

Expected structure:

```text
voice-story-services/
├── audio-ingest/
├── ravayat-api/
├── openapi/
├── compose.yaml
├── env.example
├── manage.py
├── media-policy.json
└── ravayat-api.conf
```

## 5. Configure Environment Variables

Create the production environment file:

```bash
sudo cp env.example .env
```

Edit the environment file:

```bash
sudo nano .env
```

Configure the following variables:

```env
# Public API URL
PUBLIC_ORIGIN=https://your-domain.com

# PostgreSQL
DATABASE_URL=postgresql://ravayat_app:YOUR_DB_PASSWORD@postgres:5432/ravayat_v1

# MinIO / S3
S3_ENDPOINT=http://minio:9000
S3_BUCKET=ravayat-v1
S3_ACCESS_KEY=ravayat-api
S3_SECRET_KEY=YOUR_MINIO_SECRET

# S3 Region
S3_REGION=us-east-1

# Docker network
PLATFORM_NETWORK=voice-story-platform_default

# API port
API_HOST_PORT=8780

# Audio configuration
MAX_AUDIO_SECONDS=600
AUDIO_CONCURRENCY=2

# Temporary storage
API_TMPFS_SIZE=384m
AUDIO_TMPFS_SIZE=384m
```

Replace all example credentials with your actual production credentials.

**Important configuration notes:**

- `DATABASE_URL` must point to an accessible PostgreSQL database.
- `S3_ENDPOINT` must point to your MinIO server.
- The configured S3 bucket must exist.
- The PostgreSQL user must have permission to create and modify the application schema.
- `PUBLIC_ORIGIN` must contain the actual public API origin.

Secure the environment file:

```bash
sudo chmod 600 .env
```

Never commit `.env` to Git.

## 6. Prepare Docker Network

The Compose configuration uses an external Docker network.

By default, the expected network name is:

```text
voice-story-platform_default
```

Check whether the network already exists:

```bash
sudo docker network ls
```

Inspect it:

```bash
sudo docker network inspect voice-story-platform_default
```

If the network does not exist, create it:

```bash
sudo docker network create voice-story-platform_default
```

**Important:** If your main platform is already running, reuse its existing Docker network instead of creating another network.

PostgreSQL and MinIO must be reachable from the API container through the appropriate Docker network or another configured network route.

## 7. Verify Docker Compose Configuration

Before building, validate the Compose configuration:

```bash
sudo docker compose config
```

Check the required environment variables:

```bash
sudo grep -E \
'^(PUBLIC_ORIGIN|DATABASE_URL|S3_ENDPOINT|S3_BUCKET|S3_ACCESS_KEY|S3_SECRET_KEY|PLATFORM_NETWORK|API_HOST_PORT)=' \
.env
```

Make sure all required variables are configured.

## 8. Build Docker Images

Build both services:

```bash
sudo docker compose build
```

Alternatively, force a fresh build:

```bash
sudo docker compose build --no-cache
```

Build and start everything in one command:

```bash
sudo docker compose up --build -d
```

The `-d` option runs containers in detached mode.

## 9. Database Migration

The project uses manual database migrations.

Automatic migrations are disabled in Docker Compose:

```env
AUTO_MIGRATE=false
```

Install the Python dependencies on the server:

```bash
python3 -m venv .venv

source .venv/bin/activate

pip install --upgrade pip

pip install -r ravayat-api/requirements.txt
```

Load the environment variables:

```bash
set -a
source .env
set +a
```

Run the database migration:

```bash
python manage.py migrate
```

Expected successful output:

```text
Schema installed.
```

**Important:** Back up an existing production database before applying schema changes.

## 10. Create Administrator Account

After successfully migrating the database, create the initial administrator account:

```bash
python manage.py create-admin \
    --username admin \
    --name "Administrator"
```

The script will interactively ask for the administrator password twice.

Use a strong password of at least 12 characters.

## 11. Verify Application Services

Start the containers if they are not already running:

```bash
sudo docker compose up -d
```

Check container status:

```bash
sudo docker compose ps
```

Expected services:

```text
api
audio-ingest
```

Check API health:

```bash
curl http://localhost:8780/healthz
```

Check audio-ingest health from inside its container:

```bash
sudo docker compose exec audio-ingest \
    python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
```

## 12. Run Application Preflight Checks

The project provides a preflight command to verify the database schema, audio-processing functionality, and S3 storage operations.

Make sure the application containers are running and the environment variables are loaded.

Run:

```bash
source .venv/bin/activate

set -a
source .env
set +a

python manage.py preflight
```

The checks include:

- PostgreSQL schema verification.
- Audio normalization.
- Audio rendering.
- S3 upload.
- S3 object verification.
- S3 range requests.
- S3 object deletion.

All checks should complete successfully before considering the deployment ready.

## 13. Useful Docker Commands

### Start services

```bash
sudo docker compose up -d
```

### Build and restart services

```bash
sudo docker compose up --build -d
```

### Rebuild without cache

```bash
sudo docker compose build --no-cache
sudo docker compose up -d
```

### Stop services

```bash
sudo docker compose stop
```

### Restart services

```bash
sudo docker compose restart
```

### Stop and remove containers

```bash
sudo docker compose down
```

### View running containers

```bash
sudo docker compose ps
```

### View all logs

```bash
sudo docker compose logs -f
```

### View API logs

```bash
sudo docker compose logs -f api
```

### View audio-ingest logs

```bash
sudo docker compose logs -f audio-ingest
```

### Restart only the API

```bash
sudo docker compose restart api
```

### Restart only audio-ingest

```bash
sudo docker compose restart audio-ingest
```

### Access API container shell

```bash
sudo docker compose exec api sh
```

### Access audio-ingest container shell

```bash
sudo docker compose exec audio-ingest sh
```

## 14. Updating the Application

To deploy the latest changes from the Git repository:

```bash
cd /opt/voice-story-services

sudo git pull origin main
```

Rebuild the images:

```bash
sudo docker compose build
```

Restart the services:

```bash
sudo docker compose up -d
```

Check the deployment:

```bash
sudo docker compose ps
```

Inspect logs:

```bash
sudo docker compose logs --tail=100
```

If the update introduces database schema changes, review the changes and back up the database before running:

```bash
source .venv/bin/activate

set -a
source .env
set +a

python manage.py migrate
```

## 15. Database Maintenance

The project provides a database cleanup command.

Activate the Python environment:

```bash
source .venv/bin/activate
```

Load environment variables:

```bash
set -a
source .env
set +a
```

Run cleanup:

```bash
python manage.py prune
```

This removes expired:

- Sessions.
- Idempotency records.
- Login rate-limit counters.

## 16. Troubleshooting

### Docker network does not exist

Check available networks:

```bash
sudo docker network ls
```

Create the required network if necessary:

```bash
sudo docker network create voice-story-platform_default
```

If the main platform uses a different network, update `PLATFORM_NETWORK` in `.env`.

### API cannot connect to PostgreSQL

Check the database URL:

```bash
grep DATABASE_URL .env
```

Check whether PostgreSQL is running:

```bash
sudo docker ps
```

Check connectivity from the API container:

```bash
sudo docker compose exec api python -c \
"import os; from urllib.parse import urlparse; print(urlparse(os.environ['DATABASE_URL']).hostname)"
```

Verify that the database hostname is reachable from the container.

### API cannot connect to MinIO

Check the configured endpoint:

```bash
grep S3_ENDPOINT .env
```

Check MinIO container status:

```bash
sudo docker ps
```

Verify the MinIO endpoint and credentials.

### Container keeps restarting

Inspect logs:

```bash
sudo docker compose logs --tail=200 api
```

Or:

```bash
sudo docker compose logs --tail=200 audio-ingest
```

Check container status:

```bash
sudo docker compose ps -a
```

### Port 8780 is already in use

Check the port:

```bash
sudo ss -tulpn | grep 8780
```

Change `API_HOST_PORT` in `.env` if necessary.

## 17. Production Security Notes

Before exposing the API publicly:

1. Configure HTTPS using your reverse proxy.
2. Keep PostgreSQL and MinIO ports private.
3. Use strong database and MinIO credentials.
4. Restrict access to port 8780 where possible.
5. Protect `.env` with appropriate filesystem permissions.
6. Back up PostgreSQL regularly.
7. Back up MinIO object storage.
8. Monitor application logs.
9. Configure the API's secure-cookie behavior appropriately for HTTPS deployments.

**Note:** The current Compose configuration sets `COOKIE_SECURE=false`. Review this setting in `compose.yaml` before production deployment and enable secure cookies when operating behind HTTPS.

## 18. Quick Deployment Reference

For subsequent deployments, the essential commands are:

```bash
# Navigate to the project
cd /opt/voice-story-services

# Pull latest changes
sudo git pull origin main

# Validate configuration
sudo docker compose config

# Build images
sudo docker compose build

# Start containers
sudo docker compose up -d

# Check containers
sudo docker compose ps

# Check logs
sudo docker compose logs -f

# Check API health
curl http://localhost:8780/healthz
```

## 19. Project Repository

GitHub:

https://github.com/neji78/voice-story-services

---

**Deployment:** Docker Compose  
**Application:** Ravayat Voice Story Services  
**API Port:** 8780  
**API Health Endpoint:** `/healthz`
