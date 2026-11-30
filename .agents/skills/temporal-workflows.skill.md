---
name: temporal-workflows
description: "Use when designing, implementing, or refactoring Temporal workflows, activities, workers, or triggering durable workflows from FastAPI routers."
---

# Temporal Workflows & Worker Architecture Skill

## Purpose

Defines the canonical pattern for integrating **Temporal.io** into EduHub's layered architecture (`Router -> Service -> Repository / Integration -> External Systems`) without duplicating business logic, service initialization, or LLM retries.

## When To Use

- Multi-step ETL/orchestration pipelines (e.g., `StoreLectureWorkflow`).
- Multi-store mutations and deletes requiring durability & Saga compensation (`DeleteLectureWorkflow`, `EndSessionWorkflow`, `DeleteSessionDataWorkflow`).
- Long-running batch LLM jobs (`BatchGradingWorkflow`) and scheduled RAG quality evaluation (`RAGEvalWorkflow`).
- Replacing fragile `asyncio.create_task` chains (`PersonaSummaryUpdateWorkflow`).

## When NOT To Use

- Fast synchronous reads/writes (`GET /lectures/{id}`, `POST /essay/set-reference`, `GET /assistant/summarize`).
- Real-time latency-sensitive interactive chat turns and RAG retrieval tools (`/chat`, `/chat/stream`) — protect external HTTP/Rerank calls with `tenacity` instead.

---

## 1. Feature-Based Directory Layout

```text
src/
├── core/
│   ├── settings.py              # Explicit TEMPORAL_* & EVAL_MODEL_ID (no silent fallbacks)
│   ├── container.py             # Shared ServiceContainer bootstrap (API + Worker)
│   └── request_dependencies.py  # get_temporal_client(request)
├── temporal/
│   ├── constants.py             # Workflow ID builders, tailored RetryPolicy presets & timeouts
│   ├── client.py                # Temporal Client connection helper
│   ├── staging.py               # Claim-check disk staging under STORAGE_PATH/staging/
│   ├── schedules.py             # Idempotent Temporal Schedule setup (rag-eval-schedule)
│   └── <feature>/               # Co-located per feature (lecture, session, grading, evaluation, chatbot_bg)
│       ├── schemas.py           # JSON-serializable workflow/activity DTOs
│       ├── activities.py        # Thin Activity class wrapping Services
│       └── workflow.py          # @workflow.defn orchestration & Saga logic
└── workers/
    └── temporal_worker.py       # Entrypoint: python -m workers.temporal_worker
```

---

## 2. Core Rules

### Rule 1: Services Stay Pure — Activity Classes Wrap Services
- **Never** import `temporalio` inside `src/services/`.
- Define `@activity.defn` as methods on an **Activity class** injected with Service instances via `__init__`.
- Translate domain non-retryable errors (e.g., 404/409/400) to `ApplicationError(..., non_retryable=True)` using the shared helper in `temporal/constants.py`.
- In Python files, follow `#`-only comments (`coding-standards.skill.md`, zero `"""..."""` docstrings).

### Rule 2: Shared Container (No Duplicated Wiring)
- Build providers, repos, services, shared chains, and `temporal_client` once in `src/core/container.py` (`build_container`).
- FastAPI (`src/main.py`) and `src/workers/temporal_worker.py` both call `build_container(settings)` once at startup and clean up via `close_container(container)`.

### Rule 3: No Double Retries & Tailored RetryPolicies
- LiteLLM Proxy uses `num_retries: 0`.
- Interactive Chat LLMs use `max_retries=2` in `LCOpenAI`; **Temporal Worker LLMs MUST use `max_retries=0`** so Temporal owns retries cleanly.
- Use profile-specific RetryPolicies (`FAST_DB_RETRY`, `OCR_RETRY`, `VDB_EMBED_RETRY`, `VDB_DELETE_RETRY`, `LLM_RETRY`, `SAGA_COMPENSATION_RETRY`) instead of a single generic retry policy.

### Rule 4: Payload Size & Staging + Saga Compensation
- Never pass large OCR objects or embedding vectors through Temporal history (>2MB limit). Use `temporal/staging.py` under `STORAGE_PATH/staging/` and always clean up in `finally`.
- Multi-store deletes and writes must snapshot prior state and execute idempotent Saga compensation when downstream persistence fails permanently.
- Sync `BM25Encoder` across Worker and API via atomic snapshots under `STORAGE_PATH/bm25/`.

### Rule 5: Deterministic Configuration & Docker Lifecycle
- Define `TEMPORAL_HOST`, `TEMPORAL_PORT`, `TEMPORAL_NAMESPACE`, `TEMPORAL_TASK_QUEUE` explicitly in `Settings`.
- Restart `temporal-worker` (`docker compose restart temporal-worker`) after updating Service/Activity/Workflow code.
