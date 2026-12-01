from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from dtos.redis_session_dto import RedisSessionDTO
from models.evaluation_model import (
    EvaluationModel,
    GenerationLayer,
    PerformanceLayer,
    RequestLayer,
    RetrievalLayer,
)
from schemas import GradingRequest, GradingResponse
from services.session.session_service import SessionService
from temporal.chatbot_bg import ChatbotBGActivities, PersonaSummaryUpdateWorkflow, PersonaSummaryWorkflowInput
from temporal.client import EDUHUB_DATA_CONVERTER
from temporal.evaluation import EvalActivities, RAGEvalJudgeOutput, RAGEvalWorkflow, RAGEvalWorkflowInput
from temporal.grading import BatchGradingWorkflow, BatchGradingWorkflowInput, GradingActivities
from temporal.session import (
    DeleteCollectionWorkflow,
    DeleteCollectionWorkflowInput,
    DeleteSessionDataWorkflow,
    DeleteSessionDataWorkflowInput,
    EndSessionWorkflow,
    EndSessionWorkflowInput,
    SessionActivities,
)

_TEST_QUEUE = "test-other-workflows-queue"


@pytest.mark.asyncio
async def test_end_session_workflow_preserves_redis_when_persona_fails():
    dto = RedisSessionDTO(
        user_id="u1",
        messages=[{"role": "user", "content": "Explain BFS"}],
        persona="Visual learner",
        summary=None,
    )
    redis_provider = MagicMock()
    redis_provider.get_collection = AsyncMock(return_value=dto)
    redis_provider.clear_session_collection = AsyncMock()

    embedding_service = MagicMock()
    embedding_service.embed_chunks = AsyncMock(
        return_value=(["Summary"], [[0.1, 0.2]], ["id1"], [{"user_id": "u1"}])
    )
    vdb_service = MagicMock()
    vdb_service.store_batch = AsyncMock(return_value=True)

    persona_repo = MagicMock()
    persona_repo.upsert_persona = AsyncMock(side_effect=RuntimeError("Mongo down"))

    summary_chain = MagicMock()
    summary_chain.ainvoke = AsyncMock(return_value="Generated session summary")

    session_service = SessionService(
        redis_provider=redis_provider,
        embedding_service=embedding_service,
        vdb_service=vdb_service,
        student_persona_repo=persona_repo,
        summary_chain=summary_chain,
    )
    acts = SessionActivities(session_service=session_service, vdb_service=vdb_service)

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[EndSessionWorkflow],
            activities=[
                acts.prepare_session_archive,
                acts.archive_session_vectors,
                acts.save_student_persona,
                acts.clear_redis_session,
            ],
        ):
            with pytest.raises(WorkflowFailureError):
                await env.client.execute_workflow(
                    EndSessionWorkflow.run,
                    EndSessionWorkflowInput(user_id="u1", session_id="s1"),
                    id="end-session-fail-test",
                    task_queue=_TEST_QUEUE,
                )

    vdb_service.store_batch.assert_awaited_once()
    redis_provider.clear_session_collection.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_session_and_collection_workflows():
    redis_provider = MagicMock()
    redis_provider.is_session_active = AsyncMock(return_value=True)
    vdb_service = MagicMock()
    vdb_service.delete_collection = AsyncMock(return_value={"collection_name": "lectures", "deleted": True})

    session_service = SessionService(
        redis_provider=redis_provider,
        embedding_service=MagicMock(),
        vdb_service=vdb_service,
        student_persona_repo=MagicMock(),
    )
    acts = SessionActivities(session_service=session_service, vdb_service=vdb_service)

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[DeleteSessionDataWorkflow, DeleteCollectionWorkflow],
            activities=[
                acts.validate_and_delete_vdb_sessions,
                acts.delete_student_persona_mongo,
                acts.delete_vdb_collection,
            ],
        ):
            with pytest.raises(WorkflowFailureError):
                await env.client.execute_workflow(
                    DeleteSessionDataWorkflow.run,
                    DeleteSessionDataWorkflowInput(
                        scope="session_vectors",
                        user_id="u1",
                        session_id="s1",
                    ),
                    id="del-active-sess",
                    task_queue=_TEST_QUEUE,
                )

            col_res = await env.client.execute_workflow(
                DeleteCollectionWorkflow.run,
                DeleteCollectionWorkflowInput(collection_name="lectures"),
                id="del-col-lectures",
                task_queue=_TEST_QUEUE,
            )
            assert col_res.deleted is True
            assert col_res.collection_name == "lectures"


@pytest.mark.asyncio
async def test_batch_grading_workflow_retries_sub_batch_without_repeating_completed_chunks():
    sub_batch_calls = {"count": 0}

    scorer = MagicMock()
    scorer.fetch_references = AsyncMock(
        return_value={"q1": {"question": "What is AI?", "text": "Artificial intelligence"}}
    )

    async def _grade_items(items, references, threshold):
        sub_batch_calls["count"] += 1
        # Fail on first attempt of second sub-batch (item #6)
        if items[0].answer == "ans_5" and sub_batch_calls["count"] == 2:
            raise RuntimeError("LiteLLM transient 429")
        return [
            GradingResponse(
                question_id=i.question_id,
                score=0.85,
                feedback="Good",
                reference_answer="Artificial intelligence",
                student_answer=i.answer,
            )
            for i in items
        ]

    scorer.grade_items = AsyncMock(side_effect=_grade_items)
    acts = GradingActivities(set_score_service=scorer)

    items = [GradingRequest(question_id="q1", answer=f"ans_{idx}") for idx in range(7)]

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[BatchGradingWorkflow],
            activities=[acts.load_grading_references, acts.grade_sub_batch],
        ):
            handle = await env.client.start_workflow(
                BatchGradingWorkflow.run,
                BatchGradingWorkflowInput(items=items, threshold=0.3),
                id="batch-grading-test",
                task_queue=_TEST_QUEUE,
            )
            res = await handle.result()
            progress = await handle.query(BatchGradingWorkflow.get_progress)

    assert len(res.results) == 7
    assert progress.status == "completed"
    assert progress.graded_count == 7
    # 1st batch (1 call) + 2nd batch (1 fail + 1 retry) = 3 total calls, never repeating 1st batch
    assert sub_batch_calls["count"] == 3


@pytest.mark.asyncio
async def test_persona_summary_update_workflow():
    dto = RedisSessionDTO(user_id="u1", summary="old", persona="calm", unsummarized_count=6)
    redis_provider = MagicMock()
    redis_provider.get_collection = AsyncMock(return_value=dto)
    redis_provider.save_collection = AsyncMock()

    summary_chain = MagicMock()
    summary_chain.ainvoke = AsyncMock(return_value="updated summary")
    persona_chain = MagicMock()
    persona_chain.ainvoke = AsyncMock(
        return_value=MagicMock(should_update=True, updated_persona="prefers analogies")
    )

    acts = ChatbotBGActivities(
        redis_provider=redis_provider,
        summary_chain=summary_chain,
        persona_chain=persona_chain,
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[PersonaSummaryUpdateWorkflow],
            activities=[acts.update_persona_and_summary],
        ):
            await env.client.execute_workflow(
                PersonaSummaryUpdateWorkflow.run,
                PersonaSummaryWorkflowInput(
                    student_id="u1",
                    session_id="s1",
                    user_query="Explain recursion",
                    batch_history_str="User: Explain recursion",
                    current_persona="calm",
                    current_summary="old",
                    run_persona=True,
                    run_summary=True,
                ),
                id="persona-summary-test",
                task_queue=_TEST_QUEUE,
            )

    redis_provider.save_collection.assert_awaited_once()
    saved_dto = redis_provider.save_collection.call_args.args[0]
    assert saved_dto.summary == "updated summary"
    assert saved_dto.persona == "prefers analogies"
    assert saved_dto.unsummarized_count == 0


@pytest.mark.asyncio
async def test_rag_eval_workflow_updates_evaluation_repo():
    eval_doc = EvaluationModel(
        _id="65b1234567890abcdef12345",
        request=RequestLayer(user_query="What is BFS?", session_id="s1", student_id="u1"),
        retrieval=RetrievalLayer(final_context="BFS uses a queue."),
        generation=GenerationLayer(final_answer="BFS traverses level by level using a queue."),
        performance=PerformanceLayer(latency_ms=120.0),
    )

    eval_repo = MagicMock()
    eval_repo.get_unevaluated_sessions = AsyncMock(return_value=[eval_doc])
    eval_repo.get_eval_session_by_id = AsyncMock(return_value=eval_doc)
    eval_repo.update_evaluation_results = AsyncMock(return_value=True)

    eval_llm = MagicMock()
    eval_llm.with_structured_output = MagicMock(return_value=MagicMock())

    acts = EvalActivities(
        evaluation_repo=eval_repo,
        eval_llm=eval_llm,
        judge_model_name="eduhub/eval",
    )
    acts.judge_chain = MagicMock()
    acts.judge_chain.ainvoke = AsyncMock(
        return_value=RAGEvalJudgeOutput(
            faithfulness=0.95,
            answer_relevancy=0.92,
            context_precision=0.9,
            reason="Well grounded.",
        )
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[RAGEvalWorkflow],
            activities=[acts.fetch_unevaluated_eval_ids, acts.evaluate_single_rag_session],
        ):
            handle = await env.client.start_workflow(
                RAGEvalWorkflow.run,
                RAGEvalWorkflowInput(limit=10),
                id="rag-eval-test",
                task_queue=_TEST_QUEUE,
            )
            res = await handle.result()
            progress = await handle.query(RAGEvalWorkflow.get_progress)

    assert res.total_count == 1
    assert res.evaluated_count == 1
    assert res.failed_count == 0
    assert progress.status == "completed"
    eval_repo.update_evaluation_results.assert_awaited_once()
    metrics_layer = eval_repo.update_evaluation_results.call_args.args[1]
    assert metrics_layer.is_evaluated is True
    assert metrics_layer.metrics["faithfulness"] == 0.95
    assert metrics_layer.judge_info["model"] == "eduhub/eval"


@pytest.mark.asyncio
async def test_rag_eval_workflow_skips_non_rag_and_empty_context_sessions():
    direct_doc = EvaluationModel(
        _id="65b1234567890abcdef12346",
        turn_type="direct_answer",
        request=RequestLayer(user_query="What courses am I taking?", session_id="s1", student_id="u1"),
        retrieval=RetrievalLayer(final_context=""),
        generation=GenerationLayer(final_answer="You are enrolled in CS101."),
        performance=PerformanceLayer(latency_ms=85.0),
    )
    legacy_empty_doc = EvaluationModel(
        _id="65b1234567890abcdef12347",
        request=RequestLayer(user_query="Can you clarify?", session_id="s1", student_id="u1"),
        retrieval=RetrievalLayer(final_context="   "),
        generation=GenerationLayer(final_answer="Which lecture did you mean?"),
        performance=PerformanceLayer(latency_ms=90.0),
    )

    docs_by_id = {
        "65b1234567890abcdef12346": direct_doc,
        "65b1234567890abcdef12347": legacy_empty_doc,
    }

    eval_repo = MagicMock()
    eval_repo.get_unevaluated_sessions = AsyncMock(return_value=[direct_doc, legacy_empty_doc])
    eval_repo.get_eval_session_by_id = AsyncMock(side_effect=lambda eid: docs_by_id[eid])
    eval_repo.update_evaluation_results = AsyncMock(return_value=True)

    eval_llm = MagicMock()
    eval_llm.with_structured_output = MagicMock(return_value=MagicMock())

    acts = EvalActivities(
        evaluation_repo=eval_repo,
        eval_llm=eval_llm,
        judge_model_name="eduhub/eval",
    )
    acts.judge_chain = MagicMock()
    acts.judge_chain.ainvoke = AsyncMock()

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[RAGEvalWorkflow],
            activities=[acts.fetch_unevaluated_eval_ids, acts.evaluate_single_rag_session],
        ):
            res = await env.client.execute_workflow(
                RAGEvalWorkflow.run,
                RAGEvalWorkflowInput(limit=10),
                id="rag-eval-skip-test",
                task_queue=_TEST_QUEUE,
            )

    assert res.total_count == 2
    assert res.evaluated_count == 0
    assert res.failed_count == 0
    acts.judge_chain.ainvoke.assert_not_awaited()
    assert eval_repo.update_evaluation_results.await_count == 2

    first_metrics = eval_repo.update_evaluation_results.call_args_list[0].args[1]
    second_metrics = eval_repo.update_evaluation_results.call_args_list[1].args[1]
    assert first_metrics.is_evaluated is True
    assert first_metrics.skipped_reason == "direct_answer"
    assert first_metrics.metrics == {}
    assert second_metrics.is_evaluated is True
    assert second_metrics.skipped_reason == "empty_retrieved_context"
    assert second_metrics.metrics == {}
