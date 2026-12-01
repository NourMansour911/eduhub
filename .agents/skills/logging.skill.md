---
name: logging
description: "Logging standards across EduHub FastAPI services, chatbot graph nodes, external integrations, and Temporal workflows/activities, including sandbox safety and anti-duplication rules."
---

# Logging Architecture & Standards Skill

## Purpose

Standardizes logger selection, formatting, file routing, Temporal sandbox compatibility, and zero-duplication error/event logging across the entire EduHub backend. Grounded in `src/helpers/logger.py`, `src/services/service_exceptions.py`, and `src/temporal/`.

## When To Use

- Adding logging to any service, repository, integration client, LangGraph node, or router.
- Writing or modifying `@workflow.defn` workflows, `@activity.defn` activities, or `workers/temporal_worker.py`.
- Debugging missing Temporal logs, duplicate log lines, or sandbox `RestrictedWorkflowAccessError` failures during logging.

---

## 1. Logger Selection by Layer

Each subsystem routes console output (`INFO+`) and rotating/file debug logs (`DEBUG+`) into isolated log targets (`propagate = False` on all loggers):

| Layer / Runtime Context | Required Logger | Target Log File (`STORAGE_PATH/logs/`) | Why |
| :--- | :--- | :--- | :--- |
| Services, Repos, Routers, Temporal Client/Schedules/Worker startup | `helpers.logger.get_logger(__name__)` | `app.log` (Rich Console + Rotating 5MB×5) | Shared app-level operations & `ServiceException` errors |
| Chatbot, Guardrails, RAG Subgraph & Tools | `helpers.logger.get_chatbot_logger(__name__)` | `chatbot.log` (`chatbot.<name>`) | Isolates high-volume LangGraph DAG & trace diagnostics |
| External Integrations (`Qdrant`, `Redis`, `LiteLLM`, `PromptRegistry`) | `helpers.logger.get_integrations_logger(__name__)` | `integrations.log` (`integrations.<name>`) | Isolates network/client/provider lifecycle events |
| Inside `@workflow.defn` (`workflow.py`) | `temporalio.workflow.logger` | `temporal.log` (`temporalio.workflow`) | Sandbox-safe, replay-safe (`log_during_replay=False`), attaches `workflow_id`/`run_id` |
| Inside `@activity.defn` (`activities.py`) | `temporalio.activity.logger` | `temporal.log` (`temporalio.activity`) | Attaches `activity_id`, `activity_type`, **`attempt`**, and `workflow_id` |

### Strict Boundaries
- **Services in `src/services/`** must keep using `helpers.logger` (never import `temporalio` into services).
- **Workflows in `src/temporal/<feature>/workflow.py`** must **NEVER** import `helpers.logger` or use `print()` — only `workflow.logger`.
- **Never** call `logging.basicConfig()` or attach handlers to the root `logging.getLogger()` (all EduHub loggers set `propagate = False` to prevent duplicate handler emissions).

---

## 2. Temporal Logging Bootstrap & Sandbox Safety Rule

Call `configure_temporal_logging()` (from `helpers.logger`) at worker and client startup (`src/workers/temporal_worker.py` and `create_temporal_client` in `src/temporal/client.py`):

- Configures the `"temporalio"` logger at `DEBUG` (`StreamHandler` at `INFO`, `FileHandler` at `DEBUG` to `STORAGE_PATH/logs/temporal.log`) using `PrettyFormatter`.
- Child loggers (`temporalio.workflow`, `temporalio.activity`, `temporalio.worker`) propagate up to `"temporalio"` automatically.

> [!CAUTION]
> Never attach `RichHandler`, `CustomRichHandler`, or rollover handlers touching `os.path.abspath` / `os.rename` on `emit()` to `"temporalio"` or `"temporalio.workflow"`. `workflow.logger` executes synchronously inside Temporal's deterministic sandbox thread, where lazy imports (`rich.traceback`) and OS path lookups raise `RestrictedWorkflowAccessError`.

---

## 3. Zero Duplicate Logging Rules

### Rule A: Do Not Double-Log `ServiceException` Failures
Every custom exception inheriting `ServiceException` (`src/services/service_exceptions.py`) automatically calls `logger.error(...)` inside `__init__`:

```python
# BAD: Logs the same failure twice
except Exception as exc:
    logger.error("Failed to delete vectors: %s", exc)
    raise LectureServiceException(details={"error": str(exc)}) from exc

# GOOD: ServiceException.__init__ handles centralized error logging
except Exception as exc:
    raise LectureServiceException(details={"error": str(exc)}) from exc
```

- Only log `logger.exception(...)` beforehand if capturing a full traceback on an unexpected raw failure is uniquely required before re-raising.

### Rule B: Do Not Re-Log Propagated Errors in Activities or Workflows
Temporal's `ActivityWorker` and `WorkflowWorker` already log failures automatically when an Activity raises or a Workflow fails:

- Inside `@activity.defn`: wrap domain calls with `to_temporal_error(exc)` and **re-raise without calling `activity.logger.warning/error`** right before raising.
- Inside `@workflow.defn`: do **not** call `workflow.logger.error` right before re-raising an exception.
- **When TO log errors in Workflows**: ONLY when an error is **handled/swallowed without crashing the workflow** or triggers **Saga compensation**:
  - Per-item non-fatal skip in a batch loop (`RAGEvalWorkflow` logging failed `eval_id` and continuing).
  - Swallowed cleanup failure (e.g., failing to mark status in cleanup `except`).
  - Triggering Saga rollback compensation (`StoreLectureWorkflow` / `DeleteLectureWorkflow` warning before running compensation activities).

### Rule C: Single-Owner Event Logging (Activity vs. Service)
Do not emit redundant `INFO` completion logs for the exact same operation in both an Activity and the underlying Service method:
- If the Service method already logs domain progress (`SessionService`, `post_processor.py`, `StudentStudyService`), keep `@activity.defn` quiet on success.
- Log in the Activity/Workflow layer when tracking Temporal-specific milestones (`workflow.logger.info` on workflow start, or `activity.logger.info` with Temporal context for chunk batch counts).

---

## 4. Formatting & Storage Configuration

- Prefer lazy `%s` / `%d` formatting on `logger` calls (`logger.info("Stored %d chunks", count)`) so formatting only runs when enabled and `PrettyFormatter` can inspect structured args.
- `PrettyFormatter` safely formats dict/list/`JSON` messages and `args` (both positional and `%(key)s` mapping forms) and restores original `record.msg`/`record.args` in `finally`.
- `STORAGE_PATH` is mandatory (`helpers/logger.py` raises `RuntimeError` immediately if undefined; no silent fallback to `/tmp` or cwd).
