# Chatbot Service

> A stateful, adaptive AI tutoring assistant — built as a two-level LangGraph system that orchestrates session memory, student persona, and an Agentic RAG subgraph.

**Entry point:** `chatbot_service.py` → `ChatbotService.chat()`

---

## Architecture Overview

The Chatbot Service exposes a single `chat()` method which is the primary handler for `POST /assistant/chat/{user_id}/{session_id}`. It orchestrates the full lifecycle: loading session state from Redis, invoking the chatbot graph, persisting updates, and firing off background tasks for evaluation and persona/summary updates.

### Why Cyclic DAG Over `bind_tools`?

The conventional LangChain agent pattern (`bind_tools`) operates as a loop where the LLM selects **one tool at a time**, reads its result, then decides the next tool. For a tutoring system that may need to resolve a lecture name → fetch content → simultaneously search session history, this means **N tools = N sequential LLM calls**.

This service replaces that pattern with a **Cyclic DAG architecture**:

- The **Planner** (one LLM call) emits a complete typed execution plan — a list of steps with explicit `depends_on` relationships.
- The **Executor** (no LLM) runs all dependency-satisfied steps **in parallel** via `asyncio.gather`.
- The **Reflection** node evaluates the results and triggers a targeted replan if needed — instead of silently returning empty results.

The practical effect: a query requiring 3 independent tool calls costs **1 LLM call + 3 parallel async I/O calls** instead of 3 sequential LLM + tool round trips. Tool results stay in the executor's state dictionary and are never re-tokenized through the LLM mid-execution.

### Two-Level Graph Structure

The service is built as two nested LangGraph graphs:

```
HTTP POST /assistant/chat/{user_id}/{session_id}  (or /stream)
  │
  ▼
ChatbotService.chat() / chat_stream()
  │
  ├── 1. ChatPreflightHandler.prepare_context()
  │     ├── Input validation (query length ≤ 1000 chars, student_id, session_id)
  │     ├── Load RedisSessionDTO from Redis
  │     ├── Plan rate limits check (UserRateLimiter: RPM & daily quota)
  │     ├── LiteLLM monthly budget check (LiteLLMAdminClient.check_user_budget)
  │     ├── GuardrailPipeline evaluation (Injection / Jailbreak / Off-topic gate)
  │     ├── Retrieve/cache student_courses (Redis-first, SQL fallback)
  │     └── Format messages_history & package ChatContext
  │
  ├── 2. LangGraph Execution
  │     ├── chat: ainvoke()
  │     └── chat_stream: astream_events() token-by-token (+ done event with dispatched_tasks)
  │     │
  │     ▼
  │   [Orchestrator] ── route_to_rag ──► [RAG Subgraph] ──► [Answering (Nova, plan-routed)]
  │         └──────── direct_answer ──────────────────────► [Answering (Nova, plan-routed)]
  │
  └── 3. ChatPostProcessor.process()
        ├── Append user/assistant messages to Redis session
        ├── Persist run_step_outputs to Redis contexts
        ├── Save RedisSessionDTO to Redis
        ├── push_evaluation() [fire-and-forget → MongoDB eval_sessions with turn_type & USD cost]
        └── Temporal PersonaSummaryUpdateWorkflow [if threshold met; asyncio task fallback if detached]
```

---

## Security & Guardrail Pipeline (Perimeter Gate)

**Directory:** `security/`  
**Components:** `GuardrailPipeline`, `InjectionGuard`, `NemoRailsManager`

The security pipeline operates as an **eager in-memory interception perimeter** before the LangGraph agent executes. It protects downstream LLMs from prompt injections, jailbreaks, and off-topic conversations with zero generation token cost.

```
Incoming User Query
         │
         ▼
┌────────────────────────────────────────────────────────┐
│  GuardrailPipeline.evaluate(query)                     │
│                                                        │
│  Tier 1: InjectionGuard (Meta Prompt-Guard-86M)        │
│          └── Sequence classification (~10ms, CPU)      │
│          └── If Injection/Jailbreak → Block & Exit     │
│                                                        │
│  Tier 2: NemoRailsManager (NeMo Guardrails)            │
│          └── Local embeddings (multilingual-e5-base)   │
│          └── If Pure Greeting → Warm Nova Welcome      │
│          └── If Off-Topic → Scope Redirection          │
└────────────────────────────────────────────────────────┘
         │ (Clean, in-scope academic queries)
         ▼
Proceed to Chatbot LangGraph (Orchestrator → RAG → Nova)
```

### Components

| Component | Technology | Role | Latency |
|---|---|---|---|
| **`InjectionGuard`** | `meta-llama/Prompt-Guard-86M` via `transformers` | Classifies prompt injections and jailbreak attempts using deep sequence classification | ~10–15ms (CPU) |
| **`NemoRailsManager`** | `nemoguardrails` + `sentence-transformers` | Semantic intent matching with Colang flows against diverse multi-disciplinary academic centroids | ~5–10ms (In-memory) |
| **`GuardrailPipeline`** | Unified facade | Orchestrates Tier 1 and Tier 2 evaluations; loaded eagerly as a singleton on `app.state` | ~15–20ms total |

### Short-Circuit Behavior
When a query triggers any guardrail:
1. An immediate safe response is generated without touching the LangGraph or making external LLM calls.
2. The user query and assistant response are appended to the active Redis session to maintain full chat history continuity.
3. The response is returned directly to the client with sub-20ms latency.

---

## Main Graph Nodes

**File:** `builder.py`  
**State:** `states.py` → `ChatbotState`

### Orchestrator Node (`temp=0.0`)

**File:** `nodes/orchestrator_node.py`

The Orchestrator is the first node in every request. It acts as a **query router and rewriter** — it reads the user query, the session summary, and the recent conversation history, then makes structured routing decisions using `RouteDecision` (via `function_calling`):

| Field | Type | Purpose |
|---|---|---|
| `needs_retrieval` | bool | True if the query requires fetching new data from the DB |
| `standalone_query` | str | Pronoun-resolved, context-independent version of the query |
| `needs_persona_update` | bool | True if the user reveals learning preferences or goals |
| `needs_summary_update` | bool | True if a new topic or milestone is introduced |

**Smart routing logic:**
- Returns `direct_answer` when the query is a follow-up on already-discussed content or a question about enrolled courses (already available in state).
- Returns `route_to_rag` when fresh database retrieval is needed.
- Focuses entirely on academic query resolution; queries reaching this node are already validated safe by the perimeter guardrail.

---

### RAG Node

**File:** `nodes/rag_node.py`

A thin wrapper around the RAG subgraph. The content it retrieves originates from lectures parsed via **Azure AI Document Intelligence (OCR + structural analysis)** — meaning retrieved chunks carry intact section context, not arbitrary character fragments. It:
1. Passes the current state into the RAG subgraph (using `standalone_query` if available, otherwise `user_query`).
2. Maps the subgraph output back into `ChatbotState`: `retrieved_context`, `run_step_outputs`, `rag_status`, `rag_clarification_question`, `rag_error_message`.

For the full RAG subgraph internals — DAG planning, parallel execution, Hybrid Search, RRF, Cohere reranking — see [`RAG_README.md`](agents/rag/RAG_README.md).

---

### Answering Node — Nova (`temp=0.7`)

**File:** `nodes/answering_node.py`

Nova is the final response generator. It's a **Socratic educational mentor** with a distinct persona enforced by its system prompt:

- Encourages understanding over fact-dumping; uses analogies, step-by-step breakdowns.
- Always concludes with a follow-up question to check student comprehension.
- Cites sources inline (lecture names, page references) from chunk metadata without exposing raw IDs.
- Responds in the student's preferred language.
- Remains focused on Socratic mentoring and academic tutoring, protected by perimeter guardrails.

**Short-circuit logic:**
- If `rag_status == "failed"` → returns an error message without LLM invocation.
- If `rag_status == "clarification"` → returns the clarification question directly.

**Message structure sent to LLM:**
```
SystemMessage(STATIC_SYSTEM_PROMPT)
[HumanMessage / AIMessage per message in messages_history]
SystemMessage(DYNAMIC_CONTEXT: persona + summary + courses + retrieved_context)
HumanMessage(user_query)
```

**LLM telemetry captured:** After each LLM call, the node extracts and returns `llm_usage` (prompt/completion/total tokens) and `llm_metadata` (model name, finish reason, system fingerprint) for the evaluation pipeline.

---

## Chains

**Directory:** `chains/`

| Chain | File | Temperature | Purpose |
|---|---|---|---|
| Summary | `chains/summary_chain.py` | 0.2 | Incremental merge of old summary + new interactions into a rolling session summary |
| Persona | `chains/persona_chain.py` | 0.1 | Classifies whether the persona document needs updating; outputs `PersonaUpdateDecision` with `should_update` + `updated_persona` |

Both chains are dispatched **asynchronously** via Temporal's [`PersonaSummaryUpdateWorkflow`](../../temporal/chatbot_bg/workflow.py) after the HTTP response returns (with an in-process `asyncio.create_task` fallback when `temporal_client` is not attached), avoiding latency impact while surviving API restarts.

---

## Session Lifecycle

| Event | API | What Happens |
|---|---|---|
| Session Start | `POST /session/{user_id}/{session_id}/start` | Load persona doc from MongoDB → sync LiteLLM budget & create Redis session |
| Chat | `POST /assistant/chat/{user_id}/{session_id}` | Preflight checks → read `RedisSessionDTO` → run two-level graph → post-process & schedule Temporal BG updates |
| Plan Update | `PATCH /user/{user_id}/plan` | Update subscription tier (`free`, `standard`, `premium`) across LiteLLM & active Redis sessions |
| Session End | `POST /session/{user_id}/{session_id}/end` | Temporal `EndSessionWorkflow`: summarize → embed Qdrant `sessions` → upsert MongoDB persona → clear Redis |

### RedisSessionDTO Fields

| Field | Description |
|---|---|
| `plan` | Active subscription tier (`free`, `standard`, `premium`) governing rate limits & answering model |
| `messages` | Full message history `[{role, content}]` (last 6 injected into graph) |
| `persona` | Student persona string (loaded from MongoDB, updated in-session) |
| `summary` | Rolling session summary |
| `student_courses` | Cached enrolled courses string (fetched from SQL on first request, cached for session) |
| `contexts` | `List[List[StepOutput]]` — per-turn tool outputs for cross-turn context (last 3 turns injected into RAG) |
| `unsummarized_count` | Number of messages added since the last session summary update (runs the summary chain when count reaches 6) |

### Token Management & Optimization

To prevent excessive token usage and response latency, two major optimizations are implemented in the session handler:
1. **Message Clipping**: Any message content is clipped to a maximum of 500 characters when passed to the LLM nodes (Orchestrator, Nova Answering, and Persona chains). Original full-length messages are retained in Redis/Database.
2. **Summarization Thresholding**: The rolling session summary chain is only triggered when at least 6 new messages (3 conversation turns) have accumulated. This reduces summarization calls and token consumption by up to 83%.


---

## State Schema

**File:** `states.py`

```
ChatbotState
├── user_query                  str
├── student_id                  str
├── session_id                  str
├── user_plan                   str             # "free" | "standard" | "premium" (routes AnsweringNode model)
├── student_courses             str
├── user_persona                str | None
├── session_summary             str | None
├── standalone_query            str | None      # rewritten query from Orchestrator
├── needs_persona_update        bool
├── needs_summary_update        bool
├── messages_history            List[Any]       # last 6 messages from Redis
├── retrieved_context           str | None
├── run_step_outputs            List[StepOutput]   # current turn → saved to Redis
├── dispatched_tasks            List[Dict]         # Temporal student task receipts (ChatResponse / SSE)
├── rag_status                  str | None      # "success" | "direct_answer" | "async_dispatched" | "clarification" | "failed"
├── rag_clarification_question  str | None
├── rag_error_message           str | None
├── response                    str | None
└── llm_usage_breakdown         Dict[str, Any]  # hierarchical per-node usage & metadata tree (includes total)
```

---

## Evaluation Pipeline (Fire-and-Forget + Temporal Offline Judge)

After every chat response (and guardrail short-circuit), `push_evaluation()` / `push_guardrail_evaluation()` records an `EvaluationModel` document in MongoDB (`eval_sessions`) tagged by `turn_type` (`rag_answer`, `direct_answer`, `async_dispatched`, `clarification`, `failed`, `guardrail_greeting`, `guardrail_blocked`):

| Layer | Contents |
|---|---|
| `RequestLayer` | `user_query`, `session_id`, `student_id`, `context_data` (persona, summary, guardrail metadata) |
| `RetrievalLayer` | `final_context` (formatted retrieved context string), `raw_documents` (raw `StepOutput` list), `config` |
| `GenerationLayer` | `final_answer` |
| `PerformanceLayer` | `latency_ms` (full graph wall-clock time), `token_usage` (hierarchical node tree), `cost` (calculated USD) |
| `EvaluationMetricsLayer` | Offline judge scores populated asynchronously by Temporal [`RAGEvalWorkflow`](../../temporal/evaluation/workflow.py) (`is_evaluated`, `metrics`, `judge_info`) |

---

## LLM Map

Built in `ChatbotService._init_graph_and_chains()` from `core.plans.PLANS` and `Settings.get_model_for()`:

| Key | Temperature | Used By |
|---|---|---|
| `orchestrator` | 0.0 | `OrchestratorNode` — deterministic routing (`eduhub/router`) |
| `answering_free` | 0.7 | `AnsweringNode` for Free plan (`eduhub/answering-free`) |
| `answering_standard` | 0.7 | `AnsweringNode` for Standard plan (`eduhub/answering`) |
| `answering_premium` | 0.7 | `AnsweringNode` for Premium plan (`eduhub/answering-premium`) |
| `summary` | 0.2 | `summary_chain` — controlled rolling summary generation (`eduhub/summary`) |
| `persona` | 0.1 | `persona_chain` — near-deterministic persona update decisions (`eduhub/persona`) |

When `rag_status == "async_dispatched"`, `AnsweringNode` switches context to a system notice instructing Nova to confirm background task initiation warmly without fabricating schedules/quizzes inline or leaking raw internal IDs; the structured receipt flows separately via `ChatResponse.dispatched_tasks` and SSE `done` events.

The RAG subgraph builds its own internal `rag_llm_map` from the same `lc_openai_client`.

---

## Utilities

**File:** `utils.py`

| Function | Purpose |
|---|---|
| `format_step_output(out, for_planning)` | Formats a single `StepOutput` for Planner/Reflection prompt injection |
| `format_nested_step_outputs(nested, for_planning)` | Formats `List[StepOutput]` organized by turn |
| `format_messages_history(messages)` | Converts `[{role, content}]` dicts to a readable string |
| `format_student_courses(courses)` | Formats SQL course list into a compact string for state injection |
| `format_chat_history_for_graph(messages, limit)` | Selects last N messages and formats them (applying clipping) |
| `clip_message_content(content, max_length)` | Truncates a message's content to a maximum character length and appends a notice |
| `extract_clean_content_text(content)` | Extracts readable text from a `StepOutput.content` dict (chunks, summary, raw JSON) |
| `deduplicate_tool_outputs(outputs)` | Deduplicates a list of `StepOutput` by `(tool_name, tool_args)` key |

---

## LangGraph Studio

**File:** `studio.py`

Builds the full two-level graph for LangGraph Studio visualization. Uses a `MockRedisProvider` (no-op stub) so the graph compiles and renders without live infrastructure. The `llm_map` mirrors the production service exactly.

---

## Chatbot Exceptions

**File:** `chatbot_exceptions.py`

| Exception | HTTP Status | When Used |
|---|---|---|
| `ChatbotValidationError` | 400 | Empty/too-long query, missing student_id or session_id |
| `ChatbotProcessingError` | 500 | Graph invocation failure |
| `ChatbotExternalError` | 502 | External dependency failures (DB, LLM) |
