# Student-Facing Agentic Workflows (`src/services/tasks/`)

The Student Tasks subsystem delivers long-running, personalized academic generation workflows—**multi-day study plans**, **multi-lecture mock exams**, and **historical weakness remediation packs**—exposed uniformly through **conversational LangGraph agent dispatch** (`WorkflowTools`) and **dedicated REST endpoints** (`/tasks/*`).

For underlying Temporal infrastructure, retry policies, and worker execution, see [`TEMPORAL_README.md`](../../temporal/TEMPORAL_README.md). For RAG planning & reflection integration, see [`RAG_README.md`](../chatbot/agents/rag/RAG_README.md).

---

## 1. The 3 Student Workflows at a Glance

| Workflow | Student Use Case | Data Sources Combined | Execution Strategy |
| :--- | :--- | :--- | :--- |
| [`CourseStudyPlanWorkflow`](../../temporal/student_tasks/workflow.py) | *"Build me a 5-day Data Mining study plan for the final exam"* | SQL Server syllabus + `LectureRepo` summaries + `StudentPersonaRepo` | **Bounded Map-Reduce** (`condense_lecture_for_study_plan` in waves of 3 -> `synthesize_and_save_study_plan`) |
| [`CourseQuizWorkflow`](../../temporal/student_tasks/workflow.py) | *"Generate a 15-question medium mock exam (MCQ + Essay) on Lectures 1-4"* | SQL Server syllabus + `LectureRepo` content & summaries | **Deterministic Quota Map-Reduce** (`_allocate_question_quotas` -> `generate_lecture_quiz_items` in waves of 3 -> `curate_and_save_quiz`) |
| [`WeaknessRemediationWorkflow`](../../temporal/student_tasks/workflow.py) | *"Analyze what I struggled with in Data Mining and build a revision pack"* | `EvaluationRepo` (`eval_sessions`) + Qdrant `sessions` + `StudentPersonaRepo` + Qdrant lecture search (`SearchService`) | **4-Stage Diagnostic Pipeline** (`load_student_profile_and_history` -> `diagnose_student_gaps` -> `retrieve_remediation_context` -> `synthesize_and_save_remediation_guide`) |

---

## 2. End-to-End Architecture (Dual Entry -> Single Dispatch -> Temporal -> MongoDB)

```mermaid
flowchart LR
    Chat["POST /assistant/chat/...<br/>PlannerNode -> WorkflowTools"] --> Dispatch
    REST["POST /tasks/study-plan<br/>POST /tasks/quiz<br/>POST /tasks/revision-pack"] --> Dispatch

    subgraph Preflight["TaskDispatchService (API Layer)"]
        Dispatch["dispatch_*()"]
        Budget["1. LiteLLM Budget Check<br/>(HTTP 402 if exhausted)"]
        Enrolled["2. SQL Course Enrollment Check<br/>(HTTP 403 if not enrolled)"]
        Persist["3. Insert queued record in<br/>Mongo student_artifacts"]
        Dispatch --> Budget --> Enrolled --> Persist
    end

    Persist -->|client.start_workflow| Temporal["Temporal Server<br/>eduhub-main-queue"]
    Temporal --> Worker["StudentWorkflowActivities<br/>+ StudentStudyService"]
    Worker -->|Structured Pydantic Output| Mongo[("MongoDB<br/>student_artifacts")]
    Worker -->|Optional Notification| Redis[("Redis Active Session")]
    ClientPoll["GET /tasks/{workflow_id}<br/>GET /tasks/student/{student_id}"] --> Mongo
    ClientPoll -->|Live @workflow.query get_progress| Temporal
```

---

## 3. Shared Design Principles

### 1. Preflight Fail-Fast & Zero Wasted Workflows ([`TaskDispatchService`](task_dispatch_service.py))
Both REST routes and LangGraph chat tools converge on `TaskDispatchService`:
1. **Budget Preflight (`402`)**: Checks `LiteLLMAdminClient.check_user_budget(student_id)` before enqueueing work, raising `TaskBudgetExhaustedError` if monthly spend hits the plan limit.
2. **Enrollment Guard (`403`)**: Calls `SqlServerCalling.get_student_courses(student_id)` to verify the student is enrolled in `course_id`, raising `CourseNotEnrolledError` early instead of failing minutes later inside a worker.
3. **Eager Persistence (`queued`)**: Writes an initial `StudentArtifactModel` (`status="queued"`) to MongoDB (`student_artifacts`) before returning HTTP `202 Accepted` or passing `DispatchedTaskResponse` back to the chat assistant.

### 2. Bounded Map-Reduce Waves (`MAX_CONCURRENT_LECTURE_ACTIVITIES = 3`)
Rather than firing `asyncio.gather` across an entire 15+ lecture syllabus simultaneously—and spiking LiteLLM/OpenRouter RPM limits—`CourseStudyPlanWorkflow` and `CourseQuizWorkflow` execute lecture activities in waves of `3`. Between waves, workflows update `@workflow.query get_progress` with exact `completed_steps / total_steps`.

### 3. Payload Size & Token Discipline
* **ID-First Fan-Out**: Map activities accept compact identifiers (`lecture_id`, `course_name`, `goal`), reading lecture full text (`_MAX_LECTURE_TEXT_CHARS = 24000`) or level summaries directly from `LectureRepo` / `SummarizeService` inside the worker.
* **Compact Intermediate DTOs**: Only concise structured models (`LectureStudySummary`, `LectureQuizChunkOutput`, `GapDiagnosisOutput`) flow back through Temporal workflow state into the Reduce step.
* **Deterministic Question Quota Allocation**: `_allocate_question_quotas(lectures, num_questions)` uses `divmod(num_questions, len(lectures))` inside `CourseQuizWorkflow` before fan-out, guaranteeing exact question coverage across selected lectures.

### 4. Structured Chains & Cost Attribution ([`src/services/tasks/chains/`](chains/__init__.py))
All 6 specialized chains implement structured Pydantic output (`with_structured_output`) backed by `PromptRegistry` fallback keys and LangSmith/LiteLLM attribution (`extra_body={"user": student_id}`):
* [`study_plan_chains.py`](chains/study_plan_chains.py): `STUDY_PLAN_MAP_PROMPT`, `STUDY_PLAN_REDUCE_PROMPT` -> `StudyPlanResult` (`StudyDayItem` -> `LectureStudyBlock` with checkpoint questions).
* [`quiz_chains.py`](chains/quiz_chains.py): `QUIZ_MAP_PROMPT`, `QUIZ_REDUCE_PROMPT` -> `CourseQuizResult` (`MCQQuestionItem` + `EssayQuestionItem` with `model_answer`, `grading_rubric`, and lecture `citation`).
* [`remediation_chains.py`](chains/remediation_chains.py): `GAP_DIAGNOSIS_PROMPT`, `REMEDIATION_GUIDE_PROMPT` -> `WeaknessRemediationResult` (`WeakTopicGap` with `severity`, `RemediationSection` with `worked_example`, `common_pitfalls`, `practice_prompts`, and `citations`).

Worker LLMs inside [`StudentStudyService`](student_study_service.py) always run with `max_retries=0` (`_get_worker_llm()`), while `container.py` configures the worker's `SearchService` with `llm_max_retries=0` so Temporal owns all retry backoff cleanly.

---

## 4. API & Conversational Integration

### Dedicated REST Endpoints (`POST` returns `202 Accepted`)

| Endpoint | Request Schema | Response Schema | Purpose |
| :--- | :--- | :--- | :--- |
| `POST /tasks/study-plan` | `StudyPlanTaskRequest` | `DispatchedTaskResponse` | Enqueue personalized multi-day study schedule |
| `POST /tasks/quiz` | `CourseQuizTaskRequest` | `DispatchedTaskResponse` | Enqueue mixed MCQ/Essay mock quiz with citations |
| `POST /tasks/revision-pack` | `WeaknessRemediationTaskRequest` | `DispatchedTaskResponse` | Enqueue historical weakness diagnosis & revision guide |
| `GET /tasks/{workflow_id}` | — | `TaskStatusResponse` | Query live Temporal `get_progress` while active, or finalized result from MongoDB |
| `GET /tasks/student/{student_id}` | Query: `task_type`, `limit` | `StudentTaskListResponse` | List a student's study artifacts ordered by recency |

### Conversational LangGraph Integration
* [`WorkflowTools`](../chatbot/agents/rag/retrieving/workflow_tools.py) exposes `dispatch_course_study_plan_workflow`, `dispatch_course_quiz_workflow`, and `dispatch_weakness_remediation_workflow` (`source = "temporal"`) in [`tools_registry.py`](../chatbot/agents/rag/nodes/tools_registry.py) with automatic `$student_id` and `$session_id` resolution in `ExecutorNode`.
* When every executed step succeeds with `source == "temporal"`, `RAGSubgraph` bypasses `ReflectionNode` (saving an LLM call) and returns `status = "async_dispatched"` alongside structured `dispatched_tasks`.
* `AnsweringNode` confirms background dispatch naturally without fabricating inline schedules/exams or exposing raw internal workflow IDs in prose, while `ChatResponse.dispatched_tasks` and SSE `done` payloads deliver machine-readable `DispatchedTaskResponse` metadata to the frontend.
