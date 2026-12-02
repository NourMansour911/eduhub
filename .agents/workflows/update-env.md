---
name: update-env
description: "Synchronize and validate .env files across local, docker, and deploy environments, keep settings.py, tests/conftest.py, and CI smoke tests in sync, update .example templates without secrets, and ensure docker-compose alignment."
---

# Environment & Docker Compose Synchronization Workflow (`/update-env`)

Use this workflow whenever any environment variable is added, updated, or removed, or when aligning Docker Compose, deployment environments, tests, and CI smoke tests.

---

## 🗺️ Environment Architecture & Source of Truth

```
   [src/.env] (Local Development - Source of Truth for App Variables)
       │
       ├──► 1. [src/core/settings.py] (Pydantic BaseSettings validation)
       │           │
       │           ├──► [tests/conftest.py] (Pytest dummy env defaults)
       │           └──► [.github/workflows/ci.yml] (COMMON_ENV in Docker smoke test)
       │
       ├──► 2. [src/.env.example] (Sanitized template - NO secrets/keys)
       │
       └──► 3. [docker/env/] (.env.app, .env.mongodb, .env.redis, .env.litellm, .env.temporal, .env.grafana)
                   │
                   ├──► 4. [docker/env/.env.example.*] (Sanitized docker templates)
                   │
                   └──► 5. [deploy/env/] (Exact 1:1 Mirror of docker/env/ for team/server deployment)

   [docker/docker-compose.yml] (Main Compose - Source of Truth for Services)
       │
       ├──► 6. [docker/docker-compose.example.yml] (Example Compose - compatible services & networks)
       │
       └──► 7. [deploy/docker-compose.yml] (Deployment Compose - prebuilt image + production storage)
```

---

## 📋 Step-by-Step Execution Guide for Agent

### Step 1: Inspect Changes in `src/.env`
1. Review recent modifications in `src/.env` (using git diff or reading the file).
2. Identify all:
   - Added variables.
   - Modified variable values (especially credentials, endpoints, or model IDs).
   - Removed or deprecated variables.
3. Ensure there are no stray spaces around `=` (e.g., use `KEY=value`, not `KEY = value`).

---

### Step 2: Validate & Update `src/core/settings.py`
1. Read `src/core/settings.py` and inspect the `Settings` class (inherits from `pydantic_settings.BaseSettings`).
2. Verify that **every single non-commented variable** present in `src/.env` has a corresponding field defined in `Settings`.
3. If a variable is missing in `settings.py`:
   - Add it to `Settings` with the appropriate type (`str`, `int`, `bool`, `Optional[str] = None`).
   - Decide carefully whether it should be **required** (no default) or **optional** (has a safe default / `Optional[...] = None`).
   - > [!WARNING]
     > `src/main.py` and `src/workers/temporal_worker.py` both call `get_settings()` at module **import time**. Any **required** field without a default will immediately raise `ValidationError` in tests and CI Docker smoke tests unless provided in Step 7!
4. If a variable was removed or renamed in `src/.env`, check if references in `src/` need updating and adjust `settings.py` accordingly.

---

### Step 3: Synchronize `docker/env/`
1. Compare `src/.env` with `docker/env/.env.app` (and check service-specific env files: `.env.mongodb`, `.env.redis`, `.env.litellm`, `.env.temporal`).
2. **Translate Localhost Service URLs to Docker Network Hostnames**:
   Inside Docker containers, internal dependencies must use their Docker network service or container names rather than `localhost`:

   | Service | Localhost Host (`src/.env`) | Docker Service Host (`docker/env/.env.app`) | Example in `.env.app` |
   | :--- | :--- | :--- | :--- |
   | **MongoDB** | `localhost:27017` | `mongodb:27017` | `mongodb://eduhubadmin:pass@mongodb:27017/?authSource=admin` |
   | **Qdrant** | `localhost:6333` | `qdrant:6333` | `http://qdrant:6333` |
   | **Redis** | `localhost:6379` | `chat-redis:6379` | `redis://:pass@chat-redis:6379` |
   | **LiteLLM** | `localhost:4000` | `litellm:4000` | `http://litellm:4000/v1` |
   | **Temporal** | `TEMPORAL_HOST=localhost` | `TEMPORAL_HOST=temporal` | `TEMPORAL_HOST=temporal` |

3. **Keep Service-Specific Env Files Aligned**:
   - `.env.temporal`: Keep `POSTGRES_PASSWORD` (for `temporal-db`) and `POSTGRES_PWD` (for `temporalio/auto-setup`) identical, alongside `TEMPORAL_HOST`, `TEMPORAL_PORT`, `TEMPORAL_NAMESPACE`, and `TEMPORAL_TASK_QUEUE`.
   - `.env.litellm`: Keep `LITELLM_MASTER_KEY`, provider keys (`OPENROUTER_API_KEY`, `OPENROUTER_API_KEY_EVAL`), and `DATABASE_URL` aligned with `OPENAI_API_KEY` in `.env.app` and `docker/litellm/litellm_config.yaml`.
4. **External Services (Do NOT translate)**:
   External endpoints (e.g., Azure Document Intelligence, OpenRouter `https://openrouter.ai/api/v1`, remote databases like `eduhub.onlinewebshop.net`) remain **identical**.
5. **Verbatim Transfer of Secrets**:
   > [!IMPORTANT]
   > All API keys (`OPENAI_API_KEY`, `COHERE_API_KEY`, `AZURE_DOC_KEY`, `LANGSMITH_API_KEY`, `HF_TOKEN`), tokens, passwords, and model parameters must be copied **strictly verbatim (letter-for-letter)** without modifications or truncation.

---

### Step 4: Mirror `docker/env/` to `deploy/env/`
`deploy/env/` is designed for distributing deployment secrets to collaborators or staging/production environments running Docker.

1. Inspect the files in `docker/env/`:
   - `.env.app`
   - `.env.mongodb`
   - `.env.redis`
   - `.env.litellm`
   - `.env.temporal`
   - `.env.grafana` (if present)
   - `.env.example.*` files
2. Ensure that **every single file** in `docker/env/` is mirrored into `deploy/env/`.
3. Contents of corresponding `.env` files in `deploy/env/` must be an **exact, byte-for-byte copy** of `docker/env/`, ensuring zero secret discrepancies between local Docker tests and deployment.

---

### Step 5: Generate & Update All `.example` Files
Every `.env` file must have a synchronized `.example` counterpart so that new developers can spin up the project without exposing real credentials in source control.

1. Files to maintain:
   - `src/.env` ➔ `src/.env.example`
   - `docker/env/.env.app` ➔ `docker/env/.env.example.app`
   - `docker/env/.env.mongodb` ➔ `docker/env/.env.example.mongodb`
   - `docker/env/.env.redis` ➔ `docker/env/.env.example.redis`
   - `docker/env/.env.litellm` ➔ `docker/env/.env.example.litellm`
   - `docker/env/.env.temporal` ➔ `docker/env/.env.example.temporal`
   - `docker/env/.env.grafana` ➔ `docker/env/.env.example.grafana`

2. **Sanitization Rules for `.example` files**:
   - **Retain structure and non-sensitive configurations**: Keep `APP_NAME`, `APP_VERSION`, `STORAGE_PATH`, `GENERATION_BACKEND`, `GENERATION_MODEL_ID`, per-node LiteLLM aliases, `EMBEDDING_MODEL_ID`, `EMBEDDING_MODEL_SIZE`, `TEMPORAL_*`, `VECTOR_DB_BACKEND`, `VECTOR_DB_DISTANCE_METHOD`, booleans, and internal/public endpoint URLs.
   - **Strip all secrets and API keys**: Set them to empty (`KEY=`) or safe placeholders:
     - `AZURE_DOC_KEY=`
     - `AZURE_DOC_ENDPOINT=`
     - `COHERE_API_KEY=`
     - `OPENAI_API_KEY=` (in `src/.env.example`; internal LiteLLM dev key in `docker/env/.env.example.app` if matching `.env.example.litellm`)
     - `OPENROUTER_API_KEY=` / `OPENROUTER_API_KEY_EVAL=`
     - `LANGSMITH_API_KEY=`
     - `HF_TOKEN=`
     - `MONGO_INITDB_ROOT_PASSWORD=`
     - `REDIS_PASSWORD=`
     - `POSTGRES_PASSWORD=` / `POSTGRES_PWD=`
     - `GF_SECURITY_ADMIN_PASSWORD=`
   - **Sanitize connection strings containing embedded passwords**:
     - `MONGODB_URL=` (leave blank or generic without credentials)
     - `REDIS_URL=` / `REDIS_ADDR=` (leave blank)
     - `DB_BASE_URL=` (leave blank)
   - Ensure commented-out API key alternates (e.g. `# OPENAI_API_KEY=...`, `# OPENROUTER_API_KEY_BACKUP_1=...`) have their secret tokens cleared.

---

### Step 6: Synchronize Docker Compose Configurations

Source of truth: `docker/docker-compose.yml`.

1. **Verify and Update `docker/docker-compose.example.yml`**:
   - Must use the identical 10-service architecture: `api`, `temporal-worker`, `temporal`, `temporal-db`, `temporal-ui`, `litellm`, `litellm-db`, `qdrant`, `mongodb`, `redis`.
   - Must reference the correct network (`backend`), healthchecks, `condition: service_healthy` dependencies, and persistent volumes (`eduhub_qdrant_data`, `eduhub_mongodata`, `eduhub_redis_data`, `litellm_pgdata`, `temporal_pgdata`).
   - Must point `env_file:` to the proper locations:
     - `api` & `temporal-worker`: `./env/.env.app`, `./env/.env.temporal`
     - `mongodb`: `./env/.env.mongodb`
     - `redis`: `./env/.env.redis`
     - `litellm`: `./env/.env.litellm`
     - `temporal` & `temporal-db`: `./env/.env.temporal`
   - Include clear header instructions for copying `.env.example.*` to `.env.*`.

2. **Verify and Update `deploy/docker-compose.yml`**:
   - Production differences from `docker/docker-compose.yml`:
     - Uses published image: `image: nourmansour41/eduhub:latest` instead of `build:` / `image: eduhub-app:local`.
     - Uses named storage volume: `app_storage:/app/storage` instead of local mount `../storage:/app/storage`, and does NOT mount `../src:/app`.
   - All other services, ports, container names, `healthcheck` definitions, `depends_on` conditions, commands, networks (`backend`), and `env_file` paths must stay in **complete lockstep** with `docker/docker-compose.yml`.

---

### Step 7: Synchronize `tests/conftest.py` and `.github/workflows/ci.yml`

Whenever **any** field in `src/core/settings.py` is added, renamed, or removed—or whenever `main.py` / `workers/temporal_worker.py` startup config changes—you **must** update both the test environment and the CI Docker smoke test so builds do not fail with `pydantic_core.ValidationError` at import time.

1. **Update `tests/conftest.py`**:
   - Inspect the `os.environ.setdefault(...)` block at the top of `tests/conftest.py`.
   - For every **required** field in `Settings` (and any optional field needed by test cases), add a safe dummy default:
     ```python
     os.environ.setdefault("NEW_REQUIRED_VAR", "test-value")
     ```
   - Remove obsolete entries if a setting was deleted from `Settings`.

2. **Update `.github/workflows/ci.yml` (`Smoke test container` step)**:
   - Open `.github/workflows/ci.yml` and locate the `COMMON_ENV=(...)` array inside `build_and_push_image` → `Smoke test container`.
   - Cross-check every **required** field in `src/core/settings.py` against `COMMON_ENV`:
     - Add `-e NEW_REQUIRED_VAR=<safe-dummy-value>` for any newly added required variable (even with `--lifespan off`, `uvicorn` imports `src/main.py`, which runs `Settings()` at module level!).
     - Remove or rename `-e OLD_VAR=...` if a variable was removed or renamed.
     - Never put real API keys or secrets into `ci.yml`—use safe dummy placeholders (`test-...`, `http://localhost:...`, etc.).
   - Verify the smoke test continues to exercise **both** entrypoints inside the built image:
     1. Module import check for `main` and `workers.temporal_worker`.
     2. Container HTTP check on `http://127.0.0.1:81/`.

---

### Step 8: Final Verification Checklist
Run through this checklist before concluding the turn:
- [ ] Are all variables in `src/.env` represented in `src/core/settings.py`?
- [ ] Does `tests/conftest.py` define `os.environ.setdefault(...)` for every required field in `src/core/settings.py`?
- [ ] Does `COMMON_ENV` in `.github/workflows/ci.yml` (`Smoke test container`) include every required field in `src/core/settings.py`?
- [ ] Are Docker service host names (`mongodb`, `qdrant`, `chat-redis`, `litellm`, `temporal`) correctly set in `docker/env/.env.app`?
- [ ] Were all secrets copied verbatim into `docker/env/`?
- [ ] Is `deploy/env/` identical to `docker/env/`?
- [ ] Are all `.example` files updated with all config keys, while having secrets stripped?
- [ ] Do `docker/docker-compose.example.yml` and `deploy/docker-compose.yml` reflect all changes from `docker/docker-compose.yml` (and pass `docker compose -f <file> config -q` without warnings)?
