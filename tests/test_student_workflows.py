from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from temporalio.worker import Worker
from temporalio.testing import WorkflowEnvironment

from models.evaluation_model import EvaluationModel, GenerationLayer, RequestLayer
from models.student_artifact_model import (
    CourseQuizResult,
    MCQQuestionItem,
    RemediationSection,
    StudyDayItem,
    StudyPlanResult,
    WeaknessRemediationResult,
    WeakTopicGap,
)
from integrations.vector_db.providers.qdrant_provider import QdrantDBProvider
from services.chatbot.agents.rag.retrieving.vdb.search_service import SearchService
from services.service_exceptions import ProcessingError
from services.tasks.chains import GapDiagnosisOutput, LectureQuizChunkOutput, LectureStudySummary, TopicRetrievalQuery
from services.tasks.task_exceptions import InsufficientCourseDataError, TaskBudgetExhaustedError
from temporal.client import EDUHUB_DATA_CONVERTER
from temporal.constants import is_non_retryable_domain_error, to_temporal_error
from temporal.student_tasks import (
    CourseQuizWorkflow,
    CourseQuizWorkflowInput,
    CourseStudyPlanWorkflow,
    LectureRefDTO,
    StudentHistorySnapshotDTO,
    StudentWorkflowActivities,
    StudyPlanWorkflowInput,
    SyllabusSnapshotDTO,
    WeaknessRemediationWorkflow,
    WeaknessRemediationWorkflowInput,
)

_TEST_QUEUE = "test-student-tasks-queue"


def _make_activities(study_service: MagicMock) -> list:
    acts = StudentWorkflowActivities(study_service=study_service)
    return [
        acts.mark_artifact_running,
        acts.mark_artifact_failed,
        acts.load_course_syllabus,
        acts.load_student_persona,
        acts.load_student_profile_and_history,
        acts.condense_lecture_for_study_plan,
        acts.synthesize_and_save_study_plan,
        acts.generate_lecture_quiz_items,
        acts.curate_and_save_quiz,
        acts.diagnose_student_gaps,
        acts.retrieve_remediation_context,
        acts.synthesize_and_save_remediation_guide,
        acts.notify_active_session_if_present,
    ]


@pytest.mark.asyncio
async def test_course_study_plan_workflow_wave_concurrency_and_progress():
    lectures = [
        LectureRefDTO(lecture_id=f"lec_{i}", lecture_name=f"Lecture {i}", order=i)
        for i in range(1, 6)
    ]
    active_calls = 0
    max_concurrent = 0
    condensed_calls = []

    async def _condense(lecture_id, course_name, goal, student_id, workflow_id):
        nonlocal active_calls, max_concurrent
        active_calls += 1
        max_concurrent = max(max_concurrent, active_calls)
        condensed_calls.append(lecture_id)
        try:
            return LectureStudySummary(
                lecture_id=lecture_id,
                lecture_name=f"Title {lecture_id}",
                core_concepts=[f"concept_{lecture_id}"],
                estimated_study_hours=1.5,
            )
        finally:
            active_calls -= 1

    study_service = MagicMock()
    study_service.mark_artifact_running = AsyncMock(return_value=True)
    study_service.mark_artifact_failed = AsyncMock(return_value=True)
    study_service.load_course_syllabus = AsyncMock(
        return_value=SyllabusSnapshotDTO(
            course_id="CS101",
            course_name="Data Mining",
            available_lectures=lectures,
            missing_lecture_titles=["Lecture 6"],
        )
    )
    study_service.load_student_persona = AsyncMock(return_value="Visual learner")
    study_service.condense_lecture_for_study_plan = AsyncMock(side_effect=_condense)
    study_service.synthesize_and_save_study_plan = AsyncMock(
        return_value={"workflow_id": "wf-plan-1", "artifact_id": "wf-plan-1", "status": "completed"}
    )
    study_service.notify_active_session_if_present = AsyncMock(return_value=True)

    payload = StudyPlanWorkflowInput(
        workflow_id="wf-plan-1",
        student_id="stu_1",
        course_id="CS101",
        course_name="Data Mining",
        goal="Prepare for final exam",
        days_available=5,
        hours_per_day=2.5,
        session_id="sess_1",
        user_plan="free",
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[CourseStudyPlanWorkflow],
            activities=_make_activities(study_service),
        ):
            handle = await env.client.start_workflow(
                CourseStudyPlanWorkflow.run,
                payload,
                id="wf-plan-1",
                task_queue=_TEST_QUEUE,
            )
            result = await handle.result()
            progress = await handle.query(CourseStudyPlanWorkflow.get_progress)

    assert result.status == "completed"
    assert max_concurrent <= 3
    assert len(condensed_calls) == 5
    assert progress.stage == "completed"
    assert progress.completed_steps == 6
    study_service.notify_active_session_if_present.assert_awaited_once()
    study_service.mark_artifact_failed.assert_not_awaited()


@pytest.mark.asyncio
async def test_course_quiz_workflow_deterministic_quota_and_curation():
    lectures = [
        LectureRefDTO(lecture_id=f"lec_{i}", lecture_name=f"Lecture {i}", order=i)
        for i in range(1, 5)
    ]
    quotas_seen = {}

    async def _gen_quiz(lecture_id, question_quota, difficulty, question_types, focus_topics, student_id, workflow_id):
        quotas_seen[lecture_id] = question_quota
        return LectureQuizChunkOutput(
            mcq_questions=[
                MCQQuestionItem(
                    question_id=f"{lecture_id}_q1",
                    lecture_id=lecture_id,
                    lecture_name=f"Name {lecture_id}",
                    difficulty=difficulty,
                    question="Sample question?",
                    options=["A", "B", "C", "D"],
                    correct_option_index=0,
                    explanation="Because A.",
                    citation=f"Name {lecture_id}",
                )
            ]
        )

    study_service = MagicMock()
    study_service.mark_artifact_running = AsyncMock(return_value=True)
    study_service.mark_artifact_failed = AsyncMock(return_value=True)
    study_service.load_course_syllabus = AsyncMock(
        return_value=SyllabusSnapshotDTO(
            course_id="CS101",
            course_name="Data Mining",
            available_lectures=lectures,
        )
    )
    study_service.generate_lecture_quiz_items = AsyncMock(side_effect=_gen_quiz)
    study_service.curate_and_save_quiz = AsyncMock(
        return_value={"workflow_id": "wf-quiz-1", "artifact_id": "wf-quiz-1", "status": "completed"}
    )
    study_service.notify_active_session_if_present = AsyncMock(return_value=True)

    payload = CourseQuizWorkflowInput(
        workflow_id="wf-quiz-1",
        student_id="stu_1",
        course_id="CS101",
        course_name="Data Mining",
        num_questions=10,
        difficulty="medium",
        question_types=["mcq", "essay"],
        session_id="sess_1",
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[CourseQuizWorkflow],
            activities=_make_activities(study_service),
        ):
            result = await env.client.execute_workflow(
                CourseQuizWorkflow.run,
                payload,
                id="wf-quiz-1",
                task_queue=_TEST_QUEUE,
            )

    assert result.status == "completed"
    # 10 questions across 4 ordered lectures -> deterministic [3, 3, 2, 2]
    assert [quotas_seen[f"lec_{i}"] for i in range(1, 5)] == [3, 3, 2, 2]


@pytest.mark.asyncio
async def test_course_quiz_workflow_non_retryable_error_marks_artifact_failed():
    calls = 0

    async def _fail_empty_syllabus(course_id, lecture_ids_filter=None):
        nonlocal calls
        calls += 1
        raise InsufficientCourseDataError(message="No ingested lectures exist")

    study_service = MagicMock()
    study_service.mark_artifact_running = AsyncMock(return_value=True)
    study_service.mark_artifact_failed = AsyncMock(return_value=True)
    study_service.load_course_syllabus = AsyncMock(side_effect=_fail_empty_syllabus)

    payload = CourseQuizWorkflowInput(
        workflow_id="wf-quiz-fail",
        student_id="stu_1",
        course_id="CS101",
        course_name="Data Mining",
        num_questions=5,
        difficulty="easy",
        question_types=["mcq"],
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[CourseQuizWorkflow],
            activities=_make_activities(study_service),
        ):
            with pytest.raises(Exception):
                await env.client.execute_workflow(
                    CourseQuizWorkflow.run,
                    payload,
                    id="wf-quiz-fail",
                    task_queue=_TEST_QUEUE,
                )

    assert calls == 1
    study_service.mark_artifact_failed.assert_awaited_once()
    assert study_service.mark_artifact_failed.call_args.args[0] == "wf-quiz-fail"


@pytest.mark.asyncio
async def test_weakness_remediation_workflow_happy_path():
    lectures = [LectureRefDTO(lecture_id="lec_1", lecture_name="Decision Trees", order=1)]
    study_service = MagicMock()
    study_service.mark_artifact_running = AsyncMock(return_value=True)
    study_service.mark_artifact_failed = AsyncMock(return_value=True)
    study_service.load_course_syllabus = AsyncMock(
        return_value=SyllabusSnapshotDTO(course_id="CS101", course_name="Data Mining", available_lectures=lectures)
    )
    study_service.load_student_profile_and_history = AsyncMock(
        return_value=StudentHistorySnapshotDTO(
            persona="Needs concrete numerical examples",
            recent_queries=[{"user_query": "How does Gini impurity work?", "created_at": "2026-01-01"}],
            session_summaries=["Struggled with entropy vs Gini."],
        )
    )
    study_service.diagnose_student_gaps = AsyncMock(
        return_value=GapDiagnosisOutput(
            identified_gaps=[
                WeakTopicGap(
                    topic="Gini Impurity",
                    evidence_from_history="Repeated questions on split scoring",
                    related_lecture_id="lec_1",
                    related_lecture_name="Decision Trees",
                    severity="high",
                )
            ],
            retrieval_queries=[TopicRetrievalQuery(query="Gini impurity formula", lecture_id="lec_1")],
        )
    )
    study_service.retrieve_remediation_context = AsyncMock(
        return_value=[{"id": "c1", "text": "Gini = 1 - sum(p_i^2)", "metadata": {"lecture_id": "lec_1"}}]
    )
    study_service.synthesize_and_save_remediation_guide = AsyncMock(
        return_value={"workflow_id": "wf-rem-1", "artifact_id": "wf-rem-1", "status": "completed"}
    )
    study_service.notify_active_session_if_present = AsyncMock(return_value=True)

    payload = WeaknessRemediationWorkflowInput(
        workflow_id="wf-rem-1",
        student_id="stu_1",
        course_id="CS101",
        course_name="Data Mining",
        session_id="sess_1",
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[WeaknessRemediationWorkflow],
            activities=_make_activities(study_service),
        ):
            result = await env.client.execute_workflow(
                WeaknessRemediationWorkflow.run,
                payload,
                id="wf-rem-1",
                task_queue=_TEST_QUEUE,
            )

    assert result.status == "completed"
    basis = study_service.synthesize_and_save_remediation_guide.call_args.kwargs["diagnosis_basis"]
    assert basis == {"past_eval_queries": 1, "archived_sessions": 1, "lectures_inspected": 1}


def test_fatal_http_errors_and_budget_errors_are_non_retryable():
    req = httpx.Request("POST", "http://litellm:4000/v1/chat/completions")
    for code in (400, 401, 402, 403, 404, 422):
        http_err = httpx.HTTPStatusError("fatal", request=req, response=httpx.Response(code, request=req))
        assert is_non_retryable_domain_error(http_err) is True
        try:
            raise ProcessingError(message="wrapped") from http_err
        except ProcessingError as wrapped:
            app_err = to_temporal_error(wrapped)
            assert app_err.non_retryable is True

    rate_limit = httpx.HTTPStatusError("rate limited", request=req, response=httpx.Response(429, request=req))
    assert is_non_retryable_domain_error(rate_limit) is False
    assert to_temporal_error(rate_limit).non_retryable is False
    assert to_temporal_error(TaskBudgetExhaustedError("out of credit")).non_retryable is True


@pytest.mark.asyncio
async def test_qdrant_tenacity_retry_and_search_service_worker_zero_retry():
    provider = QdrantDBProvider(url="http://localhost:6333", distance_method="cosine", vector_size=4)
    attempts = 0

    async def _flaky_query(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx.TimeoutException("transient timeout")
        return SimpleNamespace(points=[SimpleNamespace(id="p1", score=0.9, payload={"text": "ok", "metadata": {}})])

    provider.client = MagicMock()
    provider.client.query_points = AsyncMock(side_effect=_flaky_query)
    hits = await provider.search_by_vector("lectures", [0.1, 0.2, 0.3, 0.4], limit=3)
    assert attempts == 3
    assert len(hits) == 1

    lc_client = MagicMock()
    lc_client.get_langchain_llm = MagicMock(return_value=MagicMock())
    worker_search = SearchService(
        vdb_client=provider,
        embedding_client=MagicMock(),
        settings=SimpleNamespace(get_model_for=lambda _: "eduhub/rewriter", COHERE_API_KEY=""),
        langchain_client=lc_client,
        llm_max_retries=0,
    )
    assert worker_search.llm_max_retries == 0
    default_search = SearchService(
        vdb_client=provider,
        embedding_client=MagicMock(),
        settings=SimpleNamespace(get_model_for=lambda _: "eduhub/rewriter", COHERE_API_KEY=""),
        langchain_client=lc_client,
    )
    assert default_search.llm_max_retries == 2
