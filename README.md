# EduHub AI Backend

**A production-oriented, multi-agent AI educational backend combining FastAPI, Temporal.io durable workflows, a cyclic Two-Level LangGraph RAG engine, LiteLLM cost/plan governance, hybrid dense+BM25 retrieval, and multi-tier prompt-injection guardrails.**

Built with clean layered architecture (`Router -> Service -> Repository / Integration`), centralized dependency injection (`ServiceContainer`), deterministic configuration, and full Docker Compose orchestration.

---

## Architecture Overview

EduHub separates **low-latency interactive tutoring** from **long-running, fault-tolerant background workflows**:

```mermaid
flowchart TB
    Client["Client / Student App"] --> FastAPI["FastAPI API Server (:81)"]

    subgraph Interactive["Interactive AI Path"]
        FastAPI --> Preflight["Preflight Gate<br/>Validation | Plan Rate Limit | Budget Check"]
        Preflight --> Guard["Security Perimeter<br/>Prompt-Guard-86M + NeMo Guardrails"]
        Guard --> Graph["Two-Level LangGraph<br/>Orchestrator -> Cyclic RAG -> Nova Answering"]
        Graph --> Stream["REST JSON & SSE Streaming (/chat/stream)"]
    end

    subgraph AsyncDispatch["Durable Orchestration Path"]
        FastAPI --> TemporalClient["Temporal Client (EDUHUB_DATA_CONVERTER)"]
        Graph -->|WorkflowTools| Dispatch["TaskDispatchService<br/>(LiteLLM 402 + SQL Enrollment 403)"]
        Dispatch --> TemporalClient
        TemporalClient -->|gRPC| TemporalServer["Temporal Server (:7233)<br/>UI (:8088) | Hourly Eval Schedule"]
        TemporalServer -->|eduhub-main-queue| Worker["Unified Temporal Worker<br/>11 Workflows | max_retries=0"]
    end

    subgraph Data["Gateway, Stores & Shared Storage"]
        LiteLLM["LiteLLM AI Gateway (:4000)<br/>Virtual Aliases | num_retries=0"]
        Qdrant[("Qdrant v1.17<br/>Dense + Disk BM25")]
        Mongo[("MongoDB 7<br/>Lectures | Artifacts | Eval | Persona")]
        Redis[("Redis 7.4<br/>Sessions | Plan Rate Limits")]
        SQL["Course SQL API (PHP)"]
        Storage["Shared Storage Volume<br/>staging/ | bm25/ | logs/"]
    end

    Interactive --> LiteLLM
    Worker --> LiteLLM
    Interactive --> Qdrant & Mongo & Redis & SQL
    Worker --> Qdrant & Mongo & Redis & SQL & Storage
    FastAPI --> Storage
```

---

## Subsystem Documentation (Deep Dives)

Rather than crowding all implementation details into a single file, deep technical architecture lives alongside each subsystem:

| Subsystem | Documentation | What It Covers |
|---|---|---|
| **Chatbot Orchestration** | [`CHATBOT_README.md`](src/services/chatbot/CHATBOT_README.md) | Perimeter guardrails, Two-Level LangGraph, plan-based model routing, Redis memory optimization, `EvaluationModel` & USD cost tracking |
| **Agentic RAG Engine** | [`RAG_README.md`](src/services/chatbot/agents/rag/RAG_README.md) | Cyclic Planner-Executor-Reflection DAG, hybrid Qdrant+BM25+RRF+Cohere retrieval, fuzzy `NameResolver`, `tenacity` retries, `WorkflowTools` dispatch |
| **Temporal Workflows** | [`TEMPORAL_README.md`](src/temporal/TEMPORAL_README.md) | Unified worker, `EDUHUB_DATA_CONVERTER`, PEP 562 sandbox isolation, all 11 workflows, retry policy matrix, Saga compensations, Claim-Check staging, BM25 disk sync |
| **Student Study Tasks** | [`TASKS_README.md`](src/services/tasks/TASKS_README.md) | `CourseStudyPlanWorkflow`, `CourseQuizWorkflow`, `WeaknessRemediationWorkflow`, `402`/`403` preflight, bounded waves of 3, `student_artifacts`, REST + Chat dispatch |
| **Docker (Local Build)** | [`docker/README.md`](docker/README.md) | 10-service Compose stack sharing `eduhub-app:local` (`docker/api/Dockerfile`), healthchecks, shared mounts, volume ops |
| **Deploy (Prebuilt)** | [`deploy/README.md`](deploy/README.md) | Pull-and-run 10-service deployment using `nourmansour41/eduhub:latest` (local bundle; gitignored) |

---

## Key Engineering Decisions & Trade-offs

| Decision | Problem Solved | Design Choice in EduHub |
|---|---|---|
| **Temporal.io over `asyncio.create_task`** | In-process background tasks lose state on restart and leave partial writes across Qdrant & MongoDB | 11 durable workflows on `eduhub-main-queue` with Saga rollbacks (`StoreLectureWorkflow`, `DeleteLectureWorkflow`), atomic JSON Claim-Check staging, and hourly `RAGEvalWorkflow` scheduling |
| **Zero Double-Retry Split** | Retrying inside LiteLLM, OpenAI SDK, and Temporal multiplies outage tail latency (`3 × 3 × 4`) | LiteLLM runs with `num_retries: 0`; Temporal worker LLMs & worker `SearchService` set `max_retries=0` so Temporal owns exponential backoff cleanly, while interactive chat keeps `max_retries=2` |
| **Cyclic DAG over sequential `bind_tools`** | ReAct tool loops re-tokenize full tool payloads and serialize N round trips | `PlannerNode` emits a typed `PlanStep` DAG with explicit `depends_on`; `ExecutorNode` runs independent steps concurrently (`asyncio.gather`) and resolves `$student_id`, `$session_id`, and `$step_k` paths without re-entering the LLM |
| **Cross-Process BM25 Disk Sync** | `temporal-worker` indexes lectures while `api` serves sparse hybrid search queries | `QdrantDBProvider` writes atomic `{STORAGE_PATH}/bm25/{collection}.json` snapshots and checks `st_mtime_ns` across shared storage, rebuilding from Qdrant scroll if missing |
| **Two-Stage Guardrail Perimeter** | Off-topic queries and prompt injections waste downstream planner/RAG tokens | Local `Prompt-Guard-86M` CPU classifier (~10ms) + NeMo Guardrails + greeting short-circuit run before graph execution and log zero-cost telemetry |
| **Deterministic DI & Config** | Scattered globals and hidden default URLs break worker/API parity | `ServiceContainer` ([`src/core/container.py`](src/core/container.py)) wires shared clients/repos/services for both FastAPI and `temporal_worker.py`; required settings fail fast at startup |
| **Sandbox-Safe Worker Logging** | `RotatingFileHandler` performs `os.stat`/`os.rename` syscalls forbidden in Temporal's replay sandbox | `configure_temporal_logging()` attaches `StreamHandler` + `FileHandler` -> `storage/logs/temporal.log`; activity adapters map domain errors without duplicate traceback spam |

---

## Core Capabilities

### 1. Adaptive Socratic AI Tutor (`Nova`) & Agentic RAG
* **Two-Level LangGraph**: Outer `ChatbotGraph` (`OrchestratorNode` -> `RAGSubgraph` / direct bypass -> `AnsweringNode`) paired with an inner Cyclic DAG RAG subgraph (`Planner` -> `Executor` -> `Reflection` -> `Finalize`).
* **Smart Reflection Bypass**: When all executed steps dispatch async Temporal study tasks (`source == "temporal"`), `_route_after_executor` skips the `ReflectionNode` LLM call, returning structured `dispatched_tasks` receipts in `ChatResponse` and SSE `done` events.
* **Hybrid Retrieval Pipeline**: Multi-query rewriting (`2–4` variants) -> concurrent Dense + BM25 Qdrant search (`tenacity`-protected read RPCs) -> weighted Reciprocal Rank Fusion (`0.7` dense / `0.3` keyword) -> Cohere `rerank-english-v3.0` cross-encoder -> per-tool score threshold filtering.
* **Memory & Personalization**: Redis session cache (`last 6` clipped messages, `last 3` step-output turns), thresholded rolling summaries (`>= 6` unsummarized messages), MongoDB long-term `student_persona`, and Qdrant `sessions` semantic archive via Temporal `PersonaSummaryUpdateWorkflow` and `EndSessionWorkflow`.

### 2. Student-Facing Async Study Workflows
* **`CourseStudyPlanWorkflow`**: Synthesizes personalized day-by-day study schedules across an enrolled course using SQL syllabi, `LectureRepo` summaries, and `StudentPersonaRepo`.
* **`CourseQuizWorkflow`**: Distributes question quotas across selected lectures (`divmod`) and curates balanced MCQ + Essay mock exams with model answers, grading rubrics, and lecture citations.
* **`WeaknessRemediationWorkflow`**: Diagnoses recurring weaknesses from `eval_sessions`, Qdrant `sessions`, and persona memory, retrieves targeted lecture chunks, and generates worked revision packs.
* Available through both **chat tool dispatch** (`WorkflowTools`) and **REST (`/tasks/*`)**, backed by `402` budget / `403` enrollment preflight and unified MongoDB `student_artifacts` history.

### 3. Durable Content Ingestion, Essay Grading & Offline RAG Evaluation
* **Lecture Pipeline**: Azure Document Intelligence OCR -> chunking (`RecursiveChunker`) -> Claim-Check disk staging -> parallel Qdrant dense+BM25 indexing & 3-level LLM summarization (`short`, `medium`, `long`) -> MongoDB persistence with Saga rollback.
* **Automated Essay Grading**: Reference answer ingestion (`SetReferenceService`) + durable `BatchGradingWorkflow` processing essay batches of `5` with `get_progress` live polling.
* **Observability & Automated Eval**: LangSmith tracing + versioned `PromptRegistry`, per-node token/USD cost tracking (`EvaluationModel`), and unattended hourly `RAGEvalWorkflow` (`rag-eval-schedule`).

---

## Subscription Plans & LiteLLM Gateway (`src/core/plans.py`)

LiteLLM Proxy (`:4000`, `docker/litellm/litellm_config.yaml`) centralizes virtual model routing (`eduhub/router`, `eduhub/planner`, `eduhub/reflection`, `eduhub/summary`, `eduhub/persona`, `eduhub/grading`, `eduhub/rewriter`, `eduhub/eval`, `eduhub/study-tasks`) and enforces per-student monthly budgets alongside Redis RPM/daily limits:

| Plan | RPM | Daily Requests | Monthly Budget (USD) | Answering Model Alias |
|---|---:|---:|---:|---|
| `free` | 10 | 60 | `$2.00` | `eduhub/answering-free` |
| `standard` | 25 | 250 | `$15.00` | `eduhub/answering` |
| `premium` | 60 | 1000 | `$50.00` | `eduhub/answering-premium` |

Update a student's plan dynamically via `PATCH /user/{user_id}/plan` to sync LiteLLM spend limits and all active Redis sessions simultaneously.

---

## API Overview

Full interactive schemas are served at `/docs` once running (`uvicorn` on port `81`):

| Domain | Endpoints | Execution Mode |
|---|---|---|
| **Health** | `GET /` | Sync |
| **Chat & Summary** | `POST /assistant/summarize`, `POST /assistant/chat/{user_id}/{session_id}`, `POST /assistant/chat/{user_id}/{session_id}/stream` | Sync JSON / SSE + Temporal BG (`PersonaSummaryUpdateWorkflow`) |
| **RAG Evaluations** | `POST /assistant/evaluations/run` (`202`), `GET /assistant/evaluations/{workflow_id}/status` | Async Temporal (`RAGEvalWorkflow`) |
| **Student Study Tasks** | `POST /tasks/study-plan` (`202`), `POST /tasks/quiz` (`202`), `POST /tasks/revision-pack` (`202`), `GET /tasks/student/{student_id}`, `GET /tasks/{workflow_id}` | Async Temporal + `get_progress` / MongoDB `student_artifacts` |
| **Lectures** | `POST /lectures`, `GET /lectures/{lecture_id}/status`, `GET /lectures/{lecture_id}`, `GET /lectures/course/{course_id}`, `DELETE /lectures/{lecture_id}`, `DELETE /lectures/course/{course_id}` | Async / Durable Temporal + Saga |
| **Essay Grading** | `POST /essay/set-reference`, `POST /essay/grade-batch`, `GET /essay/grade-batch/{workflow_id}/status`, `GET /essay/grade-batch/{workflow_id}/result` | Sync ref / Async `BatchGradingWorkflow` |
| **Sessions & Users** | `POST /session/{user_id}/{session_id}/start`, `POST .../end`, `DELETE .../delete`, `DELETE /user/{user_id}/sessions`, `DELETE /user/{user_id}/persona`, `PATCH /user/{user_id}/plan` | Redis / Durable Temporal (`EndSessionWorkflow`, `DeleteSessionDataWorkflow`) |
| **Vector DB Admin** | `POST /vdb/{collection_name}/search`, `GET /vdb/{collection_name}/info`, `GET /vdb/{collection_name}/chunks`, `DELETE /vdb/{collection_name}` | Sync / Durable `DeleteCollectionWorkflow` |

---

## Tech Stack

- **API & Validation**: Python 3.11, FastAPI `0.123.0`, Uvicorn, Pydantic v2, Pydantic Settings
- **Durable Orchestration**: Temporal (`temporalio==1.9.0`, `temporalio/auto-setup:1.26.2`, `temporalio/ui:2.58.1`, PostgreSQL 16)
- **Agentic AI & Gateway**: LangGraph `1.1.9`, LangChain (`langchain-openai`, `langchain-core`), LiteLLM Proxy (`ghcr.io/berriai/litellm:main-stable`)
- **Retrieval & Reranking**: Qdrant (`v1.17`, Dense + custom disk-synced BM25 + RRF), Cohere (`rerank-english-v3.0`), Sentence-Transformers / HuggingFace, `tenacity`
- **Security & Parsing**: `nemoguardrails==0.24.1`, HuggingFace `Prompt-Guard-86M`, `azure-ai-documentintelligence==1.0.2`, `spacy` (`en_core_web_sm`)
- **Persistence & Caching**: MongoDB `7` (`motor`), Redis `7.4` (`redis.asyncio`)
- **Observability, Lint & Test**: LangSmith tracing, Rich + rotating/temporal file logging, `pytest` + `pytest-asyncio`, `ruff`, GitHub Actions CI (Docker Buildx + container smoke test)

---

## Quick Start

### Option A: Full Local Development Stack (Recommended)

```bash
# 1. Clone the repository
git clone https://github.com/NourMansour911/eduhub.git
cd eduhub

# 2. Prepare environment files under docker/env/
cd docker/env
cp .env.example.app .env.app
cp .env.example.mongodb .env.mongodb
cp .env.example.redis .env.redis
cp .env.example.litellm .env.litellm
cp .env.example.temporal .env.temporal
cd ../..

# 3. Copy docker/docker-compose.example.yml -> docker/docker-compose.yml (customize credentials)
cp docker/docker-compose.example.yml docker/docker-compose.yml

# 4. Build and start all 10 services (API, Temporal Worker, Temporal Server/UI, LiteLLM, DBs)
docker compose -f docker/docker-compose.yml up --build -d
```

* **FastAPI Swagger UI**: `http://localhost:81/docs`
* **Temporal Web UI**: `http://localhost:8088`
* **LiteLLM Liveliness**: `http://localhost:4000/health/liveliness`
* **Qdrant Dashboard**: `http://localhost:6333/dashboard`

### Option B: Run Without Building Locally (Prebuilt Image)
See [`deploy/README.md`](deploy/README.md) (local deployment bundle; excluded from git via `.gitignore`) to launch the 10-service stack using `nourmansour41/eduhub:latest`.

### Option C: Local Python Development (API + Worker + Tests)

```bash
pip install -r requirements.txt
python -m spacy download en_core_web_sm

# Configure src/.env (TEMPORAL_HOST=localhost is preconfigured for host runs)
cp src/.env.example src/.env

# Start FastAPI server (from project root with PYTHONPATH=src, or inside src/)
cd src && uvicorn main:app --host 0.0.0.0 --port 81 --reload

# Start unified Temporal worker in a second terminal (from src/ or PYTHONPATH=src)
python -m workers.temporal_worker
```

---

## Testing & CI Checks

EduHub includes automated `pytest` suites under `tests/` covering API endpoints, student study workflows, Temporal lecture/session/grading/eval workflows, LiteLLM plans, service layer refactoring, and evaluation cost/layer mapping:

```bash
# Lint critical syntax/undefined-name checks (mirrors .github/workflows/ci.yml)
ruff check src tests --select E9,F63,F7,F82

# Run test suite
pytest -v
```

In [`.github/workflows/ci.yml`](.github/workflows/ci.yml), `test_and_lint` runs on `workflow_dispatch` or pushes with `[ci]` / `[build]` in the commit message, and `build_and_push_image` builds `docker/api/Dockerfile`, verifies in-container ML/API/worker imports plus a live `GET /` smoke test, and pushes `${DOCKER_USERNAME}/eduhub` to Docker Hub (`[build]` / `workflow_dispatch`).

---

## Project Structure

```text
eduhub/
├── .github/workflows/ci.yml           # CI pipeline: ruff + pytest + Buildx smoke test & push
├── .agents/                           # Engineering workflows, skills, and instructions
├── .dockerignore                      # Keeps build context slim and excludes .env*, tests, docs, logs
├── deploy/                            # Local pull-only Compose bundle (gitignored; nourmansour41/eduhub)
│   ├── docker-compose.yml
│   ├── env/ & litellm/
│   └── README.md
├── docker/                            # Local development Compose stack & multi-stage Dockerfile
│   ├── api/Dockerfile
│   ├── docker-compose.example.yml     # Template copied to docker/docker-compose.yml
│   ├── env/ & litellm/
│   └── README.md
├── src/
│   ├── main.py                        # FastAPI lifespan, router mounting & ServiceContainer bootstrap
│   ├── core/                          # Settings, AppException handlers, plans.py, ServiceContainer DI
│   ├── dtos/ & schemas/               # Internal DTOs and public Pydantic API contracts
│   ├── enums/                         # Database, vector collection, and summary enums
│   ├── helpers/                       # Logging (app, chatbot, integrations, temporal.log) & utils
│   ├── integrations/                  # LiteLLM Admin, LLMFactory/PromptRegistry, Qdrant+BM25, Redis
│   ├── models/                        # MongoDB document schemas (lecture, evaluation, persona, artifact)
│   ├── repositories/                  # Async Motor data-access repositories & index bootstrap
│   ├── routers/                       # FastAPI route handlers (assistant, tasks, lectures, grading, session, user, vdb)
│   ├── services/
│   │   ├── chatbot/                   # Guardrails, Two-Level LangGraph, Cyclic RAG subgraph, PostProcessor
│   │   ├── tasks/                     # StudentStudyService, TaskDispatchService & structured task chains
│   │   ├── lectures/, chunking/, embedding/, summarize/, session/, grading/, vdb_service/
│   ├── temporal/                      # Client converter, RetryPolicies, Claim-Check staging, 11 workflows
│   │   ├── lecture/, session/, grading/, chatbot_bg/, evaluation/, student_tasks/
│   └── workers/temporal_worker.py     # Unified Temporal worker polling eduhub-main-queue
├── tests/                             # Pytest suites (API, Temporal workflows, plans, services, eval)
├── constraints-docker.txt             # Pins Linux CPU PyTorch (torch==2.11.0+cpu) for Docker/CI builds
├── langgraph.json
├── pyrefly.toml
└── requirements.txt
```
