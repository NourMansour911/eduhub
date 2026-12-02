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
| **api** | `eduhub-app:local` (`docker/api/Dockerfile`) | FastAPI REST & SSE server (`uvicorn` on `81`, `--workers 1`) | `81` |
| **temporal-worker** | `eduhub-app:local` (`docker/api/Dockerfile`) | Unified worker (`python -m workers.temporal_worker`) polling `eduhub-main-queue` | — |
| **temporal** | `temporalio/auto-setup:1.26.2` | Temporal Server workflow engine (`DB=postgres12`) | `7233` |
| **temporal-db** | `postgres:16-alpine` | Durable Temporal workflow history database | `5433` -> `5432` |
| **temporal-ui** | `temporalio/ui:2.58.1` | Temporal Web UI for inspecting runs & schedules | `8088` -> `8080` |
| **litellm** | `ghcr.io/berriai/litellm:main-stable` | LiteLLM AI Gateway (`docker/litellm/litellm_config.yaml`) | `4000` |
| **litellm-db** | `postgres:16-alpine` | LiteLLM spend, plan budget & key tracking DB | `5432` |
| **qdrant** | `qdrant/qdrant:v1.17` | Vector DB for dense embeddings + BM25 sparse vectors | `6333`, `6334` |
| **mongodb** | `mongo:7-jammy` | Primary document store (`--auth` enabled) | `27017` |
| **redis** | `redis:7.4` | Active chat sessions & RPM/daily rate limiter (`--appendonly yes`) | `6379` |

### Startup Ordering, Healthchecks & Env Isolation

- **Shared app image**: Both `api` and `temporal-worker` set `image: eduhub-app:local` alongside `build: docker/api/Dockerfile` so Compose builds and reuses a single image.
- **Healthcheck-gated dependencies**: All infrastructure services define explicit `healthcheck` probes (`qdrant` `/dev/tcp` `:6333`, `mongodb` authenticated `mongosh` ping, `redis` `REDISCLI_AUTH` ping, `litellm` `/health/liveliness` via `python3`, `temporal-db` dynamic `pg_isready`, `temporal` `temporal operator namespace describe -n default`). `api`, `temporal-worker`, `temporal`, `temporal-ui`, and `litellm` wait on `condition: service_healthy`.
- **Worker healthcheck override**: Because `docker/api/Dockerfile` defines an HTTP `HEALTHCHECK` on `:81`, `temporal-worker` overrides it with a `/proc/*/cmdline` Python check verifying `workers.temporal_worker` is alive.
- **Container-scoped env resolution**: `redis` runs `sh -c 'exec redis-server ...'` with `$$REDIS_PASSWORD` escaping so `.env.redis` is read inside the container while `redis-server` retains PID 1 signal handling; `litellm` reads `DATABASE_URL` directly from `.env.litellm`; `temporal` and `temporal-db` share `.env.temporal`.

---

## Accessing Services

- **API**: http://localhost:81
- **Swagger / OpenAPI Docs**: http://localhost:81/docs
- **Temporal Web UI**: http://localhost:8088
- **LiteLLM Proxy Liveliness**: http://localhost:4000/health/liveliness *(lightweight proxy check without probing upstream LLM providers)*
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
- **Multi-stage BuildKit build** (`# syntax=docker/dockerfile:1.7`): Compiles wheels inside an isolated `/opt/venv` with a BuildKit pip cache mount (`--mount=type=cache,target=/root/.cache/pip`) and copies only `/opt/venv` + `src/` into the lean runtime image (`PYTHONPATH=/app`)
- **Slim build context (`.dockerignore`)**: Excludes `.git`, `.agents`, `.venv`, `.env*`, `tests/`, `scripts/`, `deploy/`, `storage/`, `**/*.md`, and logs from Docker context
- **Constraints pinning & CPU PyTorch**: `constraints-docker.txt` pins `torch==2.11.0+cpu` on Linux alongside `spacy download en_core_web_sm --no-deps` to avoid CUDA image bloat
- **Single Uvicorn worker (`--workers 1`)**: Avoids duplicating ~1.5GB+ of eager PyTorch/HuggingFace guardrail weights per worker and prevents log-handler races on shared files
- **Built-in `HEALTHCHECK`**: Runs `curl -fsS http://127.0.0.1:81/` (overridden on `temporal-worker` by the Compose `/proc` check)

### Common Commands (Run from Project Root)

```bash
# Start full stack (depends_on + condition: service_healthy handles startup ordering automatically)
docker compose -f docker/docker-compose.yml up -d

# Rebuild API and Temporal worker after dependency/code changes
docker compose -f docker/docker-compose.yml up --build -d api temporal-worker

# Tail live worker or API logs
docker compose -f docker/docker-compose.yml logs -f --tail=200 api temporal-worker

# Optional: bring infrastructure up manually in stages when debugging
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
