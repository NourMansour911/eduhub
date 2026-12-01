# Docker Setup for EduHub (`docker/`)

This directory contains the local build-and-run Docker Compose setup for the full EduHub distributed backend: FastAPI API, unified Temporal worker, Temporal Server + Web UI, LiteLLM AI Gateway, Qdrant, MongoDB, and Redis.

For a pull-only deployment using the prebuilt image (`nourmansour41/eduhub:latest`), see [`../deploy/README.md`](../deploy/README.md).

---

## Quick Start (Local Development Stack)

```bash
# 1. Copy the example compose file if setting up fresh
cp docker/docker-compose.example.yml docker/docker-compose.yml

# 2. Create environment files from templates
cd docker/env
cp .env.example.app .env.app
cp .env.example.mongodb .env.mongodb
cp .env.example.redis .env.redis
cp .env.example.litellm .env.litellm
cp .env.example.temporal .env.temporal
cp .env.example.grafana .env.grafana   # optional monitoring
cd ../..

# 3. Populate API keys & database credentials in docker/env/.env.*, then build and start
docker compose -f docker/docker-compose.yml up --build -d
```

---

## Services Architecture (`docker-compose.example.yml`)

All services communicate over the `backend` bridge network:

| Service | Image / Build | Purpose | Host Port |
|---|---|---|---|
| **api** | Build (`docker/api/Dockerfile`) | FastAPI REST & SSE server (`uvicorn` on `81`) | `81` |
| **temporal-worker** | Build (`docker/api/Dockerfile`) | Unified worker (`python -m workers.temporal_worker`) polling `eduhub-main-queue` | — |
| **temporal** | `temporalio/auto-setup:1.26.2` | Temporal Server workflow engine | `7233` |
| **temporal-db** | `postgres:16-alpine` | Durable Temporal workflow history database | `5433` -> `5432` |
| **temporal-ui** | `temporalio/ui:2.33.0` | Temporal Web UI for inspecting runs & schedules | `8088` -> `8080` |
| **litellm** | `ghcr.io/berriai/litellm:main-stable` | LiteLLM AI Gateway (`docker/litellm/litellm_config.yaml`) | `4000` |
| **litellm-db** | `postgres:16-alpine` | LiteLLM spend, plan budget & key tracking DB | `5432` |
| **qdrant** | `qdrant/qdrant:v1.17` | Vector DB for dense embeddings + BM25 sparse vectors | `6333`, `6334` |
| **mongodb** | `mongo:7-jammy` | Primary document store (`--auth` enabled) | `27017` |
| **redis** | `redis:7.4` | Active chat sessions & RPM/daily rate limiter (`--appendonly yes`) | `6379` |

---

## Accessing Services

- **API**: http://localhost:81
- **Swagger / OpenAPI Docs**: http://localhost:81/docs
- **Temporal Web UI**: http://localhost:8088
- **LiteLLM Proxy Health**: http://localhost:4000/health
- **Qdrant Dashboard**: http://localhost:6333/dashboard
- **MongoDB**: `mongodb://localhost:27017` (credentials from `.env.mongodb`)
- **Redis**: `redis://localhost:6379` (password from `.env.redis`)

---

## Shared Storage & Code Mounting

Both `api` and `temporal-worker` mount:
- `../src:/app` for rapid development iteration
- `../storage:/app/storage` so **Claim-Check staging JSON files**, **BM25 snapshots (`storage/bm25/`)**, and **structured logs (`storage/logs/app.log`, `temporal.log`, etc.)** remain synchronized across both containers
- `${HF_CACHE_DIR:-~/.cache/huggingface}:/root/.cache/huggingface` so local HuggingFace guardrail weights (`Prompt-Guard-86M`) do not re-download on container restarts

---

## Building & Operations

### Build Details (`docker/api/Dockerfile`)
- **Multi-stage build** separating wheel compilation (`builder`) from a lean runtime image
- **Constraints pinning**: `constraints-docker.txt` for reproducible builds
- **spaCy + CPU PyTorch**: Installs `en_core_web_sm` and CPU PyTorch wheels to avoid CUDA image bloat

### Common Commands (Run from Project Root)

```bash
# Start full stack
docker compose -f docker/docker-compose.yml up -d

# Rebuild API and Temporal worker after dependency/code changes
docker compose -f docker/docker-compose.yml up --build -d api temporal-worker

# Tail live worker or API logs
docker compose -f docker/docker-compose.yml logs -f --tail=200 api temporal-worker

# Bring databases & Temporal/LiteLLM up before app containers
docker compose -f docker/docker-compose.yml up -d mongodb qdrant redis litellm-db temporal-db
docker compose -f docker/docker-compose.yml up -d litellm temporal temporal-ui
docker compose -f docker/docker-compose.yml up -d api temporal-worker
```

---

## Volumes & Data Management

Named volumes created by the stack:
`eduhub_qdrant_data`, `eduhub_mongodata`, `eduhub_redis_data`, `litellm_pgdata`, `temporal_pgdata`.

```bash
# Inspect or manage volumes
docker volume ls
docker volume inspect docker_eduhub_mongodata

# Clean teardown (destroys persisted database volumes!)
docker compose -f docker/docker-compose.yml down -v --remove-orphans
```

**Keep secrets out of version control!** Only `.env.example.*` templates should be committed (`docker/.gitignore` ignores populated `.env.*` secrets).
