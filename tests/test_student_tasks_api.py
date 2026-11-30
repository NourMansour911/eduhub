from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient
import pytest

from core.request_dependencies import get_task_dispatch_service
from dtos.redis_session_dto import RedisSessionDTO
from main import app
from models.student_artifact_model import StudentArtifactModel
from schemas.tasks_schema import DispatchedTaskResponse, StudentTaskListResponse, StudyPlanTaskRequest, TaskStatusResponse
from services.chatbot.agents.rag.builder import RAGSubgraph
from services.chatbot.agents.rag.states import PlanStep, PlannerOutput
from services.chatbot.nodes.answering_node import AnsweringNode
from services.chatbot.nodes.rag_node import RAGNode
from services.chatbot.states import ChatbotState
from services.tasks.task_dispatch_service import TaskDispatchService
from services.tasks.task_exceptions import CourseNotEnrolledError, TaskBudgetExhaustedError
from temporal.student_tasks.schemas import WorkflowProgressDTO


def test_tasks_rest_endpoints():
    now = datetime.now(timezone.utc)
    mock_service = MagicMock()
    mock_service.dispatch_study_plan = AsyncMock(
        return_value=DispatchedTaskResponse(
            workflow_id="study-plan:s1:CS101:abc",
            task_type="study_plan",
            status="queued",
            course_id="CS101",
            message="Started study plan",
        )
    )
    mock_service.dispatch_course_quiz = AsyncMock(
        return_value=DispatchedTaskResponse(
            workflow_id="course-quiz:s1:CS101:def",
            task_type="course_quiz",
            status="queued",
            course_id="CS101",
            message="Started quiz",
        )
    )
    mock_service.dispatch_weakness_remediation = AsyncMock(
        return_value=DispatchedTaskResponse(
            workflow_id="weakness-remediation:s1:CS101:ghi",
            task_type="weakness_remediation",
            status="queued",
            course_id="CS101",
            message="Started revision pack",
        )
    )
    mock_service.get_task_status = AsyncMock(
        return_value=TaskStatusResponse(
            workflow_id="study-plan:s1:CS101:abc",
            task_type="study_plan",
            status="running",
            progress={"stage": "condensing_lectures", "completed_steps": 2, "total_steps": 5},
            created_at=now,
        )
    )
    mock_service.list_student_tasks = AsyncMock(
        return_value=StudentTaskListResponse(
            items=[
                StudentArtifactModel(
                    workflow_id="study-plan:s1:CS101:abc",
                    student_id="s1",
                    course_id="CS101",
                    course_name="Data Mining",
                    task_type="study_plan",
                    status="completed",
                    result={"course_id": "CS101"},
                    created_at=now,
                    updated_at=now,
                )
            ]
        )
    )

    app.dependency_overrides[get_task_dispatch_service] = lambda: mock_service
    try:
        client = TestClient(app)
        res_plan = client.post(
            "/tasks/study-plan",
            json={"student_id": "s1", "course_id": "CS101", "goal": "Final exam prep", "days_available": 5},
        )
        assert res_plan.status_code == 202
        assert res_plan.json()["task_type"] == "study_plan"

        res_invalid = client.post(
            "/tasks/study-plan",
            json={"student_id": "s1", "course_id": "CS101", "goal": "Final exam prep", "days_available": 0},
        )
        assert res_invalid.status_code == 422

        res_quiz = client.post(
            "/tasks/quiz",
            json={
                "student_id": "s1",
                "course_id": "CS101",
                "num_questions": 10,
                "difficulty": "medium",
                "question_types": ["mcq"],
            },
        )
        assert res_quiz.status_code == 202
        assert res_quiz.json()["task_type"] == "course_quiz"

        res_rem = client.post(
            "/tasks/revision-pack",
            json={"student_id": "s1", "course_id": "CS101"},
        )
        assert res_rem.status_code == 202
        assert res_rem.json()["task_type"] == "weakness_remediation"

        res_list = client.get("/tasks/student/s1")
        assert res_list.status_code == 200
        assert len(res_list.json()["items"]) == 1

        res_status = client.get("/tasks/study-plan:s1:CS101:abc")
        assert res_status.status_code == 200
        assert res_status.json()["status"] == "running"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_task_dispatch_service_validation_and_status_modes():
    now = datetime.now(timezone.utc)
    temporal_client = MagicMock()
    temporal_client.start_workflow = AsyncMock()
    artifact_repo = MagicMock()
    artifact_repo.create_artifact = AsyncMock(return_value="id_1")
    artifact_repo.mark_failed = AsyncMock(return_value=True)
    sql = MagicMock()
    sql.get_student_courses = AsyncMock(return_value=[{"course_id": "CS101", "name": "Data Mining"}])
    redis = MagicMock()
    redis.get_collection = AsyncMock(return_value=RedisSessionDTO(user_id="s1", plan="standard"))
    litellm = MagicMock()
    litellm.check_user_budget = AsyncMock(return_value=(True, 0.25, 2.0))
    settings = SimpleNamespace(TEMPORAL_TASK_QUEUE="eduhub-main-queue")

    service = TaskDispatchService(temporal_client, artifact_repo, sql, redis, litellm, settings)

    # 402 budget exhaustion check
    litellm.check_user_budget = AsyncMock(return_value=(False, 2.1, 2.0))
    with pytest.raises(TaskBudgetExhaustedError):
        await service.dispatch_study_plan(
            StudyPlanTaskRequest(student_id="s1", course_id="CS101", goal="Midterm", days_available=3)
        )

    # 403 non-enrolled course check
    litellm.check_user_budget = AsyncMock(return_value=(True, 0.25, 2.0))
    with pytest.raises(CourseNotEnrolledError):
        await service.dispatch_study_plan(
            StudyPlanTaskRequest(student_id="s1", course_id="UNKNOWN", goal="Midterm", days_available=3)
        )

    # Happy dispatch
    dispatched = await service.dispatch_study_plan(
        StudyPlanTaskRequest(student_id="s1", course_id="CS101", goal="Final prep", days_available=4, session_id="sess1")
    )
    assert dispatched.status == "queued"
    artifact_repo.create_artifact.assert_awaited_once()
    temporal_client.start_workflow.assert_awaited_once()

    # Completed status reads directly from Mongo without querying Temporal
    artifact_repo.get_by_workflow_id = AsyncMock(
        return_value=StudentArtifactModel(
            workflow_id=dispatched.workflow_id,
            student_id="s1",
            course_id="CS101",
            course_name="Data Mining",
            task_type="study_plan",
            status="completed",
            result={"days": []},
            created_at=now,
            updated_at=now,
            completed_at=now,
        )
    )
    temporal_client.get_workflow_handle = MagicMock()
    completed_status = await service.get_task_status(dispatched.workflow_id)
    assert completed_status.status == "completed"
    temporal_client.get_workflow_handle.assert_not_called()

    # Running status queries Temporal progress
    handle = MagicMock()
    handle.query = AsyncMock(return_value=WorkflowProgressDTO(stage="condensing_lectures", completed_steps=1, total_steps=3))
    temporal_client.get_workflow_handle = MagicMock(return_value=handle)
    artifact_repo.get_by_workflow_id = AsyncMock(
        return_value=StudentArtifactModel(
            workflow_id=dispatched.workflow_id,
            student_id="s1",
            course_id="CS101",
            course_name="Data Mining",
            task_type="study_plan",
            status="running",
            created_at=now,
            updated_at=now,
        )
    )
    running_status = await service.get_task_status(dispatched.workflow_id)
    assert running_status.progress["stage"] == "condensing_lectures"
    handle.query.assert_awaited_once()


@pytest.mark.asyncio
async def test_rag_subgraph_skips_reflection_on_temporal_dispatch_and_answering_confirms():
    lc_client = MagicMock()
    lc_client.get_langchain_llm = MagicMock(return_value=MagicMock())
    settings = SimpleNamespace(get_model_for=lambda _: "eduhub/test")
    dispatch_service = MagicMock()
    dispatch_service.dispatch_study_plan = AsyncMock(
        return_value=DispatchedTaskResponse(
            workflow_id="study-plan:s1:CS101:999",
            task_type="study_plan",
            status="queued",
            course_id="CS101",
            message="Started building your 5-day study plan for Data Mining.",
        )
    )

    subgraph = RAGSubgraph(
        lc_openai_client=lc_client,
        settings=settings,
        vdb_tools=MagicMock(),
        mongodb_tools=MagicMock(),
        sql_tools=MagicMock(),
        redis_provider=MagicMock(),
        task_dispatch_service=dispatch_service,
    )

    reflection_called = False

    async def _fake_planner(state):
        return {
            "planner_output": PlannerOutput(
                status="plan",
                steps=[
                    PlanStep(
                        id="step_1",
                        tool_name="dispatch_course_study_plan_workflow",
                        args={
                            "student_id": "$student_id",
                            "session_id": "$session_id",
                            "course_id": "CS101",
                            "goal": "Final exam",
                            "days_available": 5,
                        },
                    )
                ],
            )
        }

    async def _spy_reflection(state):
        nonlocal reflection_called
        reflection_called = True
        return {}

    subgraph.planner_node = _fake_planner
    subgraph.reflection_node = _spy_reflection
    graph = subgraph._build_graph()

    rag_node = RAGNode(rag_subgraph=graph)
    rag_updates = await rag_node(
        ChatbotState(
            user_query="Build a 5-day study plan for Data Mining",
            student_id="s1",
            session_id="sess_99",
            student_courses="Data Mining(ID:CS101)",
        )
    )

    assert reflection_called is False
    assert rag_updates["rag_status"] == "async_dispatched"
    assert rag_updates["dispatched_tasks"][0]["workflow_id"] == "study-plan:s1:CS101:999"
    req_sent = dispatch_service.dispatch_study_plan.call_args.args[0]
    assert req_sent.session_id == "sess_99"
    assert req_sent.student_id == "s1"

    captured_messages = []

    class _FakeLLM:
        def bind(self, **kwargs):
            return self

        async def ainvoke(self, msgs, **kwargs):
            captured_messages.extend(msgs)
            return SimpleNamespace(
                content="I have started preparing your 5-day Data Mining study plan in the background.",
                usage_metadata={"input_tokens": 10, "output_tokens": 12, "total_tokens": 22},
                response_metadata={"model_name": "eduhub/answering-free"},
            )

    answering_node = AnsweringNode(llm_map={"answering_free": _FakeLLM()}, redis_provider=MagicMock())
    answer_out = await answering_node(
        ChatbotState(
            user_query="Build a 5-day study plan for Data Mining",
            student_id="s1",
            session_id="sess_99",
            user_plan="free",
            student_courses="Data Mining(ID:CS101)",
            rag_status=rag_updates["rag_status"],
            retrieved_context=rag_updates["retrieved_context"],
            dispatched_tasks=rag_updates["dispatched_tasks"],
        )
    )

    assert "started preparing" in answer_out["response"]
    assert any("ASYNC BACKGROUND TASK DISPATCHED" in str(m.content) for m in captured_messages)
