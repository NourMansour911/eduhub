# Temporal Durable Orchestration Architecture (`src/temporal/`)

EduHub runs multi-minute AI ingestion pipelines, dual-store mutations, batch LLM workloads, scheduled RAG evaluations, and multi-lecture student study workflows inside **Temporal.io** (`temporalio==1.9.0`), decoupling fragile HTTP request lifetimes from durable workflow execution.

For student-facing AI study workflows built on top of this layer, see [`TASKS_README.md`](../services/tasks/TASKS_README.md). For conversational RAG integration, see [`CHATBOT_README.md`](../services/chatbot/CHATBOT_README.md).

---

## 1. Why Temporal Over In-Process Background Tasks?

Previously, lecture ingestion ran via `asyncio.create_task` inside the FastAPI worker process, risking silent data loss on container restarts and leaving Qdrant and MongoDB inconsistent when indexing or summarization failed mid-flight. Temporal replaces ad-hoc background tasks with:

* **Crash-Safe Replay & Persistence**: Workflow execution state lives in PostgreSQL (`temporal-db`), surviving API or worker restarts.
* **Saga Compensations**: Dual-write ingestion and deletion flows (`StoreLectureWorkflow`, `DeleteLectureWorkflow`) compensate cleanly when downstream writes fail.
* **Claim-Check Payload Protection**: Multi-megabyte parsed lecture chunks and delete snapshots are staged atomically on shared disk rather than bloating Temporal's event history.
* **Centralized Retry Governance**: Worker LLMs run with `max_retries=0`, letting Temporal manage exponential backoff without stacking hidden SDK retries.

---

## 2. System Topology & Shared Dependency Injection

Both the **FastAPI API server** (`api`) and the **unified worker process** (`temporal-worker`) run against the same [`ServiceContainer`](../core/container.py) factory (`build_container`) and connect via `EDUHUB_DATA_CONVERTER` on the `eduhub-main-queue` task queue.

```mermaid
flowchart TB
    subgraph API["FastAPI API Container (api:81)"]
        Routers["FastAPI Routers<br/>/lectures, /session, /user, /essay, /assistant, /tasks"]
        Chat["ChatbotService & PostProcessor"]
        Client["Temporal Client<br/>EDUHUB_DATA_CONVERTER"]
    end

    subgraph Temporal["Temporal Infrastructure"]
        Server["Temporal Server<br/>temporal:7233"]
        PG[("temporal-db<br/>PostgreSQL 16")]
        UI["Temporal Web UI<br/>localhost:8088"]
        Sched["Hourly Schedule<br/>rag-eval-schedule"]
    end

    subgraph Worker["Unified Worker (python -m workers.temporal_worker)"]
        DI["ServiceContainer<br/>include_chatbot=False"]
        Reg["11 Registered Workflows & Bound Activity Classes"]
    end

    subgraph Shared["Shared Data & Storage Layer"]
        Storage["Shared Storage Volume (/app/storage)<br/>staging/ | bm25/ | logs/temporal.log"]
        Mongo[("MongoDB 7")]
        Qdrant[("Qdrant v1.17<br/>Dense + BM25")]
        Redis[("Redis 7.4")]
        LLM["LiteLLM Proxy (:4000)<br/>num_retries: 0"]
    end

    Routers --> Client
    Chat --> Client
    Client -->|gRPC| Server
    Server <--> PG
    UI --> Server
    Sched -->|every 1h| Server
    Server -->|Poll eduhub-main-queue| Worker
    Worker --> DI --> Reg
    Worker --> Storage
    API --> Storage
    Worker --> Mongo
    Worker --> Qdrant
    Worker --> Redis
    Worker --> LLM
```

---

## 3. Core Architectural Primitives

### A. Unified Worker & Bound Activity Classes ([`src/workers/temporal_worker.py`](../workers/temporal_worker.py))
A single worker listens on `settings.TEMPORAL_TASK_QUEUE` (`eduhub-main-queue`) and registers all **11 workflows** alongside bound activity methods instantiated from `ServiceContainer` (`build_container(settings, include_chatbot=False, connect_temporal=True)`). Activity classes receive dependencies cleanly through constructor injection:
* `LectureActivities`
* `SessionActivities`
* `GradingActivities`
* `ChatbotBGActivities`
* `EvalActivities`
* `StudentWorkflowActivities`

### B. Pydantic Payload Converter ([`src/temporal/client.py`](client.py))
`EDUHUB_DATA_CONVERTER` wraps `CompositePayloadConverter` with `_PydanticJSONEncoder` and `_PydanticTypeConverter` (using Pydantic `TypeAdapter`), allowing strongly typed `BaseModel` workflow inputs, activity returns, and `@workflow.query` DTOs without manual `dict` serialization.

### C. PEP 562 Lazy Package Exports ([`src/temporal/__init__.py`](__init__.py))
`src/temporal/__init__.py` uses `__getattr__` (`lazy_getattr`) rather than eagerly importing Temporal client helpers or heavy runtime clients at package import time, preventing non-deterministic I/O libraries from polluting Temporal's workflow validation sandbox.

### D. Sandbox-Safe Logging ([`configure_temporal_logging`](../helpers/logger.py#L165-L188))
Worker startup (`temporal_worker.py`) and client creation (`create_temporal_client`) configure the `temporalio` root logger with a `StreamHandler` and a plain `logging.FileHandler` writing to `storage/logs/temporal.log` instead of `RotatingFileHandler`—avoiding `os.stat` / `os.rename` rollover syscalls inside Temporal's workflow sandbox. Activity adapters delegate domain exception translation to `to_temporal_error()` without double-logging exceptions already recorded by `ServiceException` or Temporal's `ActivityWorker`.

---

## 4. Complete Workflow Inventory (11 Workflows)

| Module | Workflow | Workflow ID Pattern | Purpose & Execution Semantics |
| :--- | :--- | :--- | :--- |
| [`lecture/`](lecture/workflow.py) | `StoreLectureWorkflow` | `store-lecture-{lecture_id}` | Parses via Azure Document Intelligence, stages chunks, runs `embed_and_index_vdb` + `generate_lecture_summaries` in parallel, saves MongoDB metadata. Exposes `@workflow.query get_status`. |
| [`lecture/`](lecture/workflow.py) | `DeleteLectureWorkflow` | `delete-{scope}-{target_id}` | Snapshots and deletes MongoDB lecture records first, deletes Qdrant vectors, restores MongoDB snapshot on Qdrant failure, and always cleans staging files. |
| [`session/`](session/workflow.py) | `EndSessionWorkflow` | `end-session-{user_id}-{session_id}` | Summarizes & extracts persona via LLM, embeds summary vectors into Qdrant `sessions`, upserts MongoDB persona, and deletes Redis session last (only after durable writes succeed). |
| [`session/`](session/workflow.py) | `DeleteSessionDataWorkflow` | `delete-session-{scope}-{target_id}` | Deletes Qdrant session vectors (`user_sessions`) or MongoDB persona (`user_persona`); rejects deletion with non-retryable domain error if active Redis sessions exist. |
| [`session/`](session/workflow.py) | `DeleteCollectionWorkflow` | `delete-collection-{collection_name}` | Deletes an entire Qdrant collection and prunes its disk BM25 snapshot. |
| [`grading/`](grading/workflow.py) | `BatchGradingWorkflow` | `batch-grading-{uuid4().hex}` | Loads reference answers once (`load_grading_references`), then grades essay submissions in sequential sub-batches of `_GRADING_SUB_BATCH_SIZE = 5` with heartbeats and `get_progress` query support. |
| [`chatbot_bg/`](chatbot_bg/workflow.py) | `PersonaSummaryUpdateWorkflow` | `persona-summary-{user_id}-{session_id}-{hex8}` | Dispatched asynchronously after `ChatPostProcessor` turns when rolling summary or persona refresh thresholds trigger. |
| [`evaluation/`](evaluation/workflow.py) | `RAGEvalWorkflow` | `rag-eval-{uuid4().hex}` / Schedule `rag-eval-schedule` | Fetches up to `limit` unevaluated `eval_sessions` records and scores each sequentially via LLM-as-a-Judge (`EvalActivities`). Worker registers an hourly Temporal `Schedule` with `ScheduleOverlapPolicy.SKIP`. |
| [`student_tasks/`](student_tasks/workflow.py) | `CourseStudyPlanWorkflow` | `study-plan:{student_id}:{course_id}:{hex8}` | Bounded Map-Reduce personalized day-by-day study scheduler across an enrolled course. |
| [`student_tasks/`](student_tasks/workflow.py) | `CourseQuizWorkflow` | `course-quiz:{student_id}:{course_id}:{hex8}` | Bounded Map-Reduce exam generator with fair lecture quota distribution and model answers/rubrics. |
| [`student_tasks/`](student_tasks/workflow.py) | `WeaknessRemediationWorkflow` | `weakness-remediation:{student_id}:{course_id}:{hex8}` | Multi-store gap diagnosis -> targeted VDB retrieval -> focused revision guide generation. |

---

## 5. Resilience Engineering Patterns

### Zero Double-Retry Split
Retrying an LLM call simultaneously inside LiteLLM, OpenAI SDK, and Temporal multiplies latency and token burn during upstream outages (`3 × 3 × 4` attempts). EduHub enforces a clean split:
1. **LiteLLM Proxy** ([`docker/litellm/litellm_config.yaml`](../../docker/litellm/litellm_config.yaml)): Global `num_retries: 0` (fail fast).
2. **Temporal Worker LLMs**: Worker chains (`StudentStudyService._get_worker_llm`, worker-mode `SearchService(llm_max_retries=0)`) disable client retries (`max_retries=0`) so Temporal `RetryPolicy` owns scheduling cleanly.
3. **Interactive API Chat**: Retains fast client-side `max_retries=2` outside Temporal for low-latency chat UX.

### Tailored `RetryPolicy` Matrix ([`src/temporal/constants.py`](constants.py))

| Policy Constant | Initial Interval | Backoff | Max Interval | Max Attempts | Intended Workload |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `FAST_DB_RETRY` | `1s` | `1.5x` | `5s` | `3` | MongoDB & Redis lookups/writes, artifact state transitions |
| `EXTERNAL_FETCH_RETRY` | `2s` | `2.0x` | `15s` | `3` | PHP/SQL course syllabus & enrollment APIs |
| `OCR_RETRY` | `5s` | `2.0x` | `60s` | `3` | Azure Document Intelligence PDF/PPTX parsing |
| `VDB_EMBED_RETRY` | `5s` | `2.0x` | `60s` | `3` | Dense/BM25 encoding & Qdrant batch upsert |
| `VDB_SEARCH_RETRY` | `3s` | `2.0x` | `30s` | `3` | Multi-query hybrid retrieval + Cohere reranking |
| `VDB_DELETE_RETRY` | `2s` | `2.0x` | `30s` | `5` | Qdrant vector/collection cleanup |
| `LLM_RETRY` | `5s` | `2.0x` | `45s` | `4` | Standard per-lecture or per-turn LLM activities |
| `HEAVY_LLM_RETRY` | `10s` | `2.0x` | `60s` | `3` | Multi-lecture synthesis, quiz curation, batch grading |
| `SAGA_COMPENSATION_RETRY` | `2s` | `2.0x` | `30s` | `5` | Rollback / Mongo restore compensation steps |

### Fatal Domain & HTTP 4xx Protection
`is_non_retryable_domain_error()` walks exception `__cause__` chains and converts domain errors (`ValidationError`, `NotFoundError`, `LectureConflictError`, `TaskBudgetExhaustedError`, `CourseNotEnrolledError`, active-session blocks) plus HTTP status codes `{400, 401, 402, 403, 404, 422}` into non-retryable Temporal `ApplicationError` instances via `to_temporal_error()`. Synchronous routes calling `execute_durable_workflow()` unwrap these via `raise_http_from_workflow_error()` back into exact FastAPI `AppException` status codes and `error_code`s.

### Claim-Check Staging & Saga Rollback ([`src/temporal/staging.py`](staging.py))
`save_staging_json()` writes payloads via `tempfile.mkstemp` + atomic `os.replace` under `{STORAGE_PATH}/staging/`, passing only the compact file path (`staging_path`) through workflow history:
* **Store Saga**: If `save_lecture_mongo` or parallel `generate_lecture_summaries` fails after VDB indexing (`self._vdb_indexed = True`), `StoreLectureWorkflow` invokes `LectureActivities.rollback_qdrant_lecture` before re-raising, and `finally:` removes the staging file.
* **Delete Saga**: `DeleteLectureWorkflow` snapshots MongoDB documents before deleting them; if Qdrant deletion fails, `restore_mongo_lectures` restores them from the staging snapshot.

### Cross-Process BM25 Disk Sync ([`qdrant_provider.py`](../integrations/vector_db/providers/qdrant_provider.py))
Since `temporal-worker` indexes new lectures while `api` serves hybrid Qdrant queries, `QdrantDBProvider` persists BM25 statistics atomically to `{STORAGE_PATH}/bm25/{collection}.json` and checks `st_mtime_ns` (`_load_bm25_if_newer()`) across the shared storage volume before encoding sparse queries—rebuilding from Qdrant scroll (`_rebuild_bm25_from_collection`) if no snapshot exists on disk.
