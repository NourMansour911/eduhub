from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from dtos.redis_session_dto import RedisSessionDTO
from repositories.evaluation_repo import EvaluationRepo
from services.chatbot.post_processor import (
    ChatPostProcessor,
    calculate_llm_cost,
    classify_chat_turn_type,
)
from services.chatbot.preflight import ChatContext, ChatPreflightHandler
from services.chatbot.security.guardrail_pipeline import GuardrailPipeline
from services.chatbot.security.injection_guard import InjectionResult
from services.chatbot.security.nemo_guard.rails_manager import NemoRailResult, NemoRailsManager


class _FakeAsyncCursor:
    def __init__(self, docs):
        self._docs = list(docs)
        self.sort_args = None
        self.limit_arg = None

    def sort(self, field, direction):
        self.sort_args = (field, direction)
        return self

    def limit(self, value):
        self.limit_arg = value
        return self

    def __aiter__(self):
        self._iter = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


def test_calculate_llm_cost_includes_nested_rag_nodes_and_skips_totals():
    usage_tree = {
        "orchestrator": {
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
            "metadata": {"model": "eduhub/router"},
        },
        "rag": {
            "planner_1": {
                "usage": {"prompt_tokens": 2000, "completion_tokens": 500},
                "metadata": {"model": "eduhub/planner"},
            },
            "reflection_1": {
                "usage": {"prompt_tokens": 1500, "completion_tokens": 100},
                "metadata": {"model": "eduhub/reflection"},
            },
            "total": {
                "usage": {"prompt_tokens": 3500, "completion_tokens": 600},
                "metadata": {},
            },
        },
        "answering": {
            "usage": {"prompt_tokens": 3000, "completion_tokens": 1000},
            "metadata": {"model": "gpt-4o-mini"},
        },
        "total": {
            "usage": {"prompt_tokens": 7500, "completion_tokens": 1800},
            "metadata": {},
        },
    }

    # orchestrator: (1000*0.14 + 200*0.28)/1e6 = 0.000196
    # planner_1:    (2000*0.14 + 500*0.28)/1e6 = 0.000420
    # reflection_1: (1500*0.14 + 100*0.28)/1e6 = 0.000238
    # answering:    (3000*0.15 + 1000*0.60)/1e6 = 0.001050
    expected = round(0.000196 + 0.000420 + 0.000238 + 0.001050, 6)
    assert calculate_llm_cost(usage_tree) == expected


@pytest.mark.parametrize(
    ("rag_status", "context", "expected"),
    [
        ("success", "[Chunk 1]\nBFS uses a queue.", "rag_answer"),
        ("success", "   ", "direct_answer"),
        ("direct_answer", "", "direct_answer"),
        ("clarification", "", "clarification"),
        ("async_dispatched", "[SYSTEM NOTICE]", "async_dispatched"),
        ("failed", "", "failed"),
        (None, "Some retrieved context", "rag_answer"),
        (None, "", "direct_answer"),
    ],
)
def test_classify_chat_turn_type(rag_status, context, expected):
    assert classify_chat_turn_type(rag_status, context) == expected


@pytest.mark.asyncio
async def test_push_evaluation_marks_non_rag_turns_skipped_and_keeps_rag_pending():
    eval_repo = MagicMock()
    eval_repo.add_eval_session = AsyncMock(return_value="eval_1")

    processor = ChatPostProcessor(
        redis_provider=MagicMock(),
        evaluation_repo=eval_repo,
        summary_chain=MagicMock(),
        persona_chain=MagicMock(),
    )

    await processor.push_evaluation(
        user_query="Explain BFS",
        context="[Chunk 1]\nBFS traverses level by level.",
        answer="BFS uses a queue.",
        student_id="stu_1",
        session_id="sess_1",
        rag_status="success",
    )
    rag_doc = eval_repo.add_eval_session.call_args.args[0]
    assert rag_doc.turn_type == "rag_answer"
    assert rag_doc.evaluation.is_evaluated is False
    assert rag_doc.evaluation.skipped_reason is None

    for non_rag_status, ctx_text in (
        ("direct_answer", ""),
        ("clarification", ""),
        ("async_dispatched", "[SYSTEM NOTICE]"),
        ("failed", ""),
    ):
        eval_repo.add_eval_session.reset_mock()
        await processor.push_evaluation(
            user_query="Query",
            context=ctx_text,
            answer="Reply",
            student_id="stu_1",
            session_id="sess_1",
            rag_status=non_rag_status,
        )
        doc = eval_repo.add_eval_session.call_args.args[0]
        assert doc.turn_type == non_rag_status
        assert doc.evaluation.is_evaluated is True
        assert doc.evaluation.skipped_reason == non_rag_status
        assert doc.evaluation.metrics == {}


@pytest.mark.asyncio
async def test_push_guardrail_evaluation_separates_greetings_from_blocks():
    eval_repo = MagicMock()
    eval_repo.add_eval_session = AsyncMock(return_value="eval_g")
    processor = ChatPostProcessor(
        redis_provider=MagicMock(),
        evaluation_repo=eval_repo,
        summary_chain=MagicMock(),
        persona_chain=MagicMock(),
    )
    ctx = ChatContext(
        student_id="stu_1",
        session_id="sess_1",
        user_query="hello",
        student_plan="free",
        collection=RedisSessionDTO(user_id="stu_1"),
        is_guardrail_blocked=True,
        guardrail_response="Hello! I am Nova.",
    )

    await processor.push_guardrail_evaluation(
        ctx=ctx,
        action="short_circuit_greeting",
        violation_type=None,
        score=0.0,
        latency_ms=4.32,
    )
    greeting_doc = eval_repo.add_eval_session.call_args.args[0]
    assert greeting_doc.turn_type == "guardrail_greeting"
    assert greeting_doc.evaluation.metrics["blocked"] == 0.0
    assert greeting_doc.performance.latency_ms == 4.32
    assert greeting_doc.evaluation.evaluated_at is not None

    eval_repo.add_eval_session.reset_mock()
    await processor.push_guardrail_evaluation(
        ctx=ctx,
        action="short_circuit_off_topic",
        violation_type="off_topic",
        score=0.0,
        latency_ms=6.78,
    )
    blocked_doc = eval_repo.add_eval_session.call_args.args[0]
    assert blocked_doc.turn_type == "guardrail_blocked"
    assert blocked_doc.evaluation.metrics["blocked"] == 1.0
    assert blocked_doc.performance.latency_ms == 6.78


@pytest.mark.asyncio
async def test_nemo_rails_and_guardrail_pipeline_distinguish_greeting_vs_off_topic():
    manager = NemoRailsManager.__new__(NemoRailsManager)
    manager.rails = MagicMock()

    manager.rails.generate_async = AsyncMock(
        return_value=SimpleNamespace(
            response=[{"content": "Hello! I am Nova."}],
            log=SimpleNamespace(activated_rails=[SimpleNamespace(name="greeting")]),
        )
    )
    greeting_res = await manager.evaluate("hello")
    assert greeting_res == NemoRailResult(
        is_intercepted=True,
        rail_name="greeting",
        response_text="Hello! I am Nova.",
    )

    manager.rails.generate_async = AsyncMock(
        return_value=SimpleNamespace(
            response=[{"content": "Please ask an academic question."}],
            log=SimpleNamespace(activated_rails=[SimpleNamespace(name="off topic")]),
        )
    )
    off_topic_res = await manager.evaluate("best pasta recipe")
    assert off_topic_res == NemoRailResult(
        is_intercepted=True,
        rail_name="off_topic",
        response_text="Please ask an academic question.",
    )

    pipeline = GuardrailPipeline.__new__(GuardrailPipeline)
    pipeline.injection_guard = MagicMock()
    pipeline.injection_guard.evaluate = MagicMock(
        return_value=InjectionResult(is_safe=True, label="BENIGN", score=0.99)
    )
    pipeline.nemo_rails = manager

    decision = await pipeline.evaluate("best pasta recipe")
    assert decision.is_blocked is True
    assert decision.action == "short_circuit_off_topic"
    assert decision.violation_type == "off_topic"


@pytest.mark.asyncio
async def test_preflight_captures_measured_guardrail_latency():
    redis_provider = MagicMock()
    redis_provider.save_collection = AsyncMock()
    guardrail_pipeline = MagicMock()
    guardrail_pipeline.evaluate = AsyncMock(
        return_value=SimpleNamespace(
            is_blocked=True,
            action="short_circuit_greeting",
            response_text="Hi there!",
            violation_type=None,
            score=0.0,
        )
    )
    handler = ChatPreflightHandler(
        redis_provider=redis_provider,
        rate_limiter=MagicMock(),
        sql_tools=MagicMock(),
        guardrail_pipeline=guardrail_pipeline,
    )

    dto = RedisSessionDTO(user_id="stu_1")
    is_blocked, reply, action, violation_type, score, latency_ms = await handler.evaluate_guardrails(
        "hi",
        dto,
        "sess_1",
    )
    assert is_blocked is True
    assert reply == "Hi there!"
    assert action == "short_circuit_greeting"
    assert violation_type is None
    assert score == 0.0
    assert isinstance(latency_ms, float)
    assert 0.0 <= latency_ms < 10.0


@pytest.mark.asyncio
async def test_evaluation_repo_queries_sort_fifo_and_filter_guardrail_turns():
    recorded_queries = []
    cursors = []

    def _find(query):
        recorded_queries.append(query)
        cursor = _FakeAsyncCursor([])
        cursors.append(cursor)
        return cursor

    collection = MagicMock()
    collection.find = MagicMock(side_effect=_find)
    db_client = {"eval_sessions": collection}

    repo = EvaluationRepo(db_client)
    await repo.get_unevaluated_sessions(limit=25)
    await repo.get_recent_student_sessions("stu_1", limit=10)
    await repo.get_recent_student_sessions("stu_1", limit=10, include_guardrail_turns=True)

    assert recorded_queries[0] == {"evaluation.is_evaluated": False}
    assert cursors[0].sort_args == ("created_at", 1)
    assert cursors[0].limit_arg == 25

    assert recorded_queries[1] == {
        "request.student_id": "stu_1",
        "turn_type": {"$nin": ["guardrail_blocked", "guardrail_greeting"]},
        "request.context_data.guardrail_action": {"$exists": False},
    }
    assert cursors[1].sort_args == ("created_at", -1)
    assert cursors[1].limit_arg == 10

    assert recorded_queries[2] == {"request.student_id": "stu_1"}
