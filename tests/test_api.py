from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core import get_settings
from core.request_dependencies import (
    get_chatbot_service,
    get_lecture_service,
    get_session_service,
    get_set_reference_service,
    get_set_score_service,
    get_summarize_service,
    get_temporal_client,
    get_vdb_service,
)
from routers.assistant_router import assistant_route
from routers.grading_router import grading_route
from routers.home_router import home_route
from routers.lecture_router import lecture_route
from routers.session_router import session_route
from routers.user_router import user_route
from routers.vectordb_router import vectordb_route
from schemas import BatchGradingResponse, GradingResponse
from temporal.lecture.schemas import DeleteLectureWorkflowResult, LectureWorkflowStatusDTO
from temporal.session.schemas import (
    DeleteCollectionWorkflowResult,
    DeleteSessionDataWorkflowResult,
    EndSessionWorkflowResult,
)

TEST_course_ID = "test_course"
TEST_LECTURE_ID = "test_lecture"
TEST_COLLECTION_NAME = "test_collection"
TEST_USER_ID = "test_user"
TEST_SESSION_ID = "test_session"


class HomeResponseSchema(BaseModel):
    app_name: str
    version: str
    status: str
    timestamp: str


class _DummySettings:
    APP_NAME = "test_eduhub"
    APP_VERSION = "test_0.0.0"
    TEMPORAL_TASK_QUEUE = "test-eduhub-queue"


@pytest.fixture
def mock_temporal_client():
    client = MagicMock()
    client.start_workflow = AsyncMock(return_value=MagicMock(id="mock-wf-id"))

    def _execute_workflow_side_effect(workflow_run, arg, **kwargs):
        wf_qualname = getattr(workflow_run, "__qualname__", str(workflow_run))
        if "DeleteLectureWorkflow" in wf_qualname:
            return DeleteLectureWorkflowResult(deleted_count=1)
        if "EndSessionWorkflow" in wf_qualname:
            return EndSessionWorkflowResult(summary="Session ended summary", vdb_record_id="vdb_1")
        if "DeleteSessionDataWorkflow" in wf_qualname:
            scope = getattr(arg, "scope", "session_vectors")
            if scope == "user_persona":
                return DeleteSessionDataWorkflowResult(
                    deleted=True,
                    user_id=arg.user_id,
                    message="Persona deleted",
                )
            return DeleteSessionDataWorkflowResult(
                deleted=True,
                user_id=arg.user_id,
                session_id=getattr(arg, "session_id", None),
                message="Session vectors deleted",
            )
        if "DeleteCollectionWorkflow" in wf_qualname:
            return DeleteCollectionWorkflowResult(collection_name=arg.collection_name, deleted=True)
        return {}

    client.execute_workflow = AsyncMock(side_effect=_execute_workflow_side_effect)

    default_handle = MagicMock()
    default_handle.query = AsyncMock(
        return_value=LectureWorkflowStatusDTO(
            lecture_id=TEST_LECTURE_ID,
            status="running",
            stage="indexing_and_summarizing",
            chunks_count=12,
            vdb_indexed=False,
        )
    )
    default_handle.result = AsyncMock(
        return_value=BatchGradingResponse(
            results=[
                GradingResponse(
                    score=0.9,
                    feedback="Great",
                    student_answer="Student answer text",
                    question_id="q_1",
                    reference_answer="Ref",
                )
            ]
        )
    )
    client.get_workflow_handle = MagicMock(return_value=default_handle)
    return client


@pytest.fixture
def mock_lecture_service():
    mock = AsyncMock()
    mock.get_lecture = AsyncMock(
        return_value={
            "lecture_id": TEST_LECTURE_ID,
            "lecture_name": "Test Lecture",
            "course_id": TEST_course_ID,
            "course_name": "Test course",
            "content": "Test lecture content",
            "summaries": {},
        }
    )
    mock.get_lectures_by_course = AsyncMock(return_value={"items": []})
    return mock


@pytest.fixture
def mock_summarize_service():
    mock = AsyncMock()
    mock.get_summary = AsyncMock(return_value="This is a test summary.")
    return mock


@pytest.fixture
def mock_set_reference_service():
    mock = AsyncMock()
    mock.store_reference = AsyncMock(return_value={"question_id": "q_1"})
    return mock


@pytest.fixture
def mock_set_score_service():
    return AsyncMock()


@pytest.fixture
def mock_vdb_service():
    mock = MagicMock()
    mock.search_api = AsyncMock(
        return_value={
            "collection_name": TEST_COLLECTION_NAME,
            "query": "test query",
            "returned_chunks": 0,
            "chunks": [],
        }
    )
    mock.get_collection_info = AsyncMock(
        return_value={
            "collection_name": TEST_COLLECTION_NAME,
            "vector_size": 768,
            "chunk_count": 0,
        }
    )
    mock.get_chunks = AsyncMock(
        return_value={
            "collection_name": TEST_COLLECTION_NAME,
            "page": 1,
            "limit": 10,
            "total_chunks": 0,
            "total_pages": 0,
            "returned_chunks": 0,
            "chunks": [],
        }
    )
    return mock


@pytest.fixture
def mock_chatbot_service():
    mock = AsyncMock()
    mock.chat = AsyncMock(return_value={"ai_response": "Test AI response"})
    return mock


@pytest.fixture
def mock_session_service():
    mock = AsyncMock()
    mock.start_session = AsyncMock(
        return_value={"cache_key": f"user:{TEST_USER_ID}:session:{TEST_SESSION_ID}"}
    )
    return mock


@pytest.fixture
def client(
    mock_temporal_client,
    mock_lecture_service,
    mock_summarize_service,
    mock_set_reference_service,
    mock_set_score_service,
    mock_vdb_service,
    mock_chatbot_service,
    mock_session_service,
) -> TestClient:
    app = FastAPI()
    app.include_router(home_route)
    app.include_router(lecture_route)
    app.include_router(assistant_route)
    app.include_router(grading_route)
    app.include_router(vectordb_route)
    app.include_router(session_route)
    app.include_router(user_route)

    app.dependency_overrides[get_settings] = lambda: _DummySettings()
    app.dependency_overrides[get_temporal_client] = lambda: mock_temporal_client
    app.dependency_overrides[get_lecture_service] = lambda: mock_lecture_service
    app.dependency_overrides[get_summarize_service] = lambda: mock_summarize_service
    app.dependency_overrides[get_set_reference_service] = lambda: mock_set_reference_service
    app.dependency_overrides[get_set_score_service] = lambda: mock_set_score_service
    app.dependency_overrides[get_vdb_service] = lambda: mock_vdb_service
    app.dependency_overrides[get_chatbot_service] = lambda: mock_chatbot_service
    app.dependency_overrides[get_session_service] = lambda: mock_session_service

    return TestClient(app)


class TestHealthEndpoints:
    def test_root_endpoint_returns_200(self, client):
        response = client.get("/")
        assert response.status_code == 200

    def test_root_endpoint_response_schema(self, client):
        response = client.get("/")
        data = HomeResponseSchema.model_validate(response.json())
        assert data.app_name == "test_eduhub"
        assert data.version == "test_0.0.0"
        assert data.status == "running"
        assert data.timestamp

    def test_root_endpoint_response_structure(self, client):
        response = client.get("/")
        data = response.json()
        required_fields = {"app_name", "version", "status", "timestamp"}
        assert required_fields.issubset(set(data.keys()))


class TestLectureEndpoints:
    def test_post_store_lecture_returns_202(self, client, mock_temporal_client):
        payload = {
            "url": "https://example.com/lecture.pdf",
            "lecture_id": TEST_LECTURE_ID,
            "lecture_name": "Test Lecture",
            "course_id": TEST_course_ID,
            "course_name": "Test course",
        }
        response = client.post("/lectures", json=payload)
        assert response.status_code == 202
        mock_temporal_client.start_workflow.assert_awaited_once()

    def test_post_store_lecture_response_has_required_fields(self, client):
        payload = {
            "url": "https://example.com/lecture.pdf",
            "lecture_id": TEST_LECTURE_ID,
            "lecture_name": "Test Lecture",
            "course_id": TEST_course_ID,
            "course_name": "Test course",
        }
        response = client.post("/lectures", json=payload)
        data = response.json()
        assert data["status"] == "accepted"
        assert data["lecture_id"] == TEST_LECTURE_ID
        assert data["workflow_id"] == f"store-lecture-{TEST_LECTURE_ID}"

    def test_get_lecture_status_returns_200(self, client):
        response = client.get(f"/lectures/{TEST_LECTURE_ID}/status")
        assert response.status_code == 200
        data = response.json()
        assert data["lecture_id"] == TEST_LECTURE_ID
        assert data["stage"] == "indexing_and_summarizing"
        assert data["chunks_count"] == 12

    def test_get_lecture_by_id_returns_200(self, client):
        response = client.get(f"/lectures/{TEST_LECTURE_ID}")
        assert response.status_code == 200

    def test_get_lecture_by_id_returns_lecture_data(self, client):
        response = client.get(f"/lectures/{TEST_LECTURE_ID}")
        data = response.json()
        assert data["lecture_id"] == TEST_LECTURE_ID
        assert data["course_id"] == TEST_course_ID
        assert "lecture_name" in data
        assert "course_name" in data
        assert "content" in data

    def test_get_lectures_by_course_returns_200(self, client):
        response = client.get(f"/lectures/course/{TEST_course_ID}")
        assert response.status_code == 200

    def test_get_lectures_by_course_returns_list(self, client):
        response = client.get(f"/lectures/course/{TEST_course_ID}")
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    def test_delete_lecture_by_id_returns_200(self, client, mock_temporal_client):
        response = client.delete(f"/lectures/{TEST_LECTURE_ID}")
        assert response.status_code == 200
        assert response.json()["deleted_count"] == 1
        mock_temporal_client.execute_workflow.assert_awaited_once()

    def test_delete_lectures_by_course_returns_200(self, client, mock_temporal_client):
        response = client.delete(f"/lectures/course/{TEST_course_ID}")
        assert response.status_code == 200
        assert response.json()["deleted_count"] == 1
        mock_temporal_client.execute_workflow.assert_awaited_once()


class TestAssistantEndpoints:
    def test_post_summarize_returns_200(self, client):
        payload = {"lecture_id": TEST_LECTURE_ID, "length": 0}
        response = client.post("/assistant/summarize", json=payload)
        assert response.status_code == 200

    def test_post_summarize_returns_summary(self, client):
        payload = {"lecture_id": TEST_LECTURE_ID, "length": 0}
        response = client.post("/assistant/summarize", json=payload)
        assert response.json()["summary"] == "This is a test summary."

    def test_post_chat_returns_200(self, client):
        payload = {"message": "What is in this lecture?"}
        response = client.post(
            f"/assistant/chat/{TEST_USER_ID}/{TEST_SESSION_ID}",
            json=payload,
        )
        assert response.status_code == 200

    def test_post_chat_returns_response(self, client):
        payload = {"message": "What is in this lecture?"}
        response = client.post(
            f"/assistant/chat/{TEST_USER_ID}/{TEST_SESSION_ID}",
            json=payload,
        )
        assert response.json()["ai_response"] == "Test AI response"

    def test_post_run_evaluations_returns_202(self, client, mock_temporal_client):
        response = client.post("/assistant/evaluations/run", json={"limit": 25})
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "accepted"
        assert data["workflow_id"].startswith("rag-eval-")
        mock_temporal_client.start_workflow.assert_awaited_once()

    def test_get_evaluation_status_returns_200(self, client, mock_temporal_client):
        mock_temporal_client.get_workflow_handle.return_value.query = AsyncMock(
            return_value=SimpleNamespace(
                status="evaluating",
                evaluated_count=5,
                failed_count=0,
                total_count=10,
                error=None,
            )
        )
        response = client.get("/assistant/evaluations/rag-eval-abc/status")
        assert response.status_code == 200
        data = response.json()
        assert data["evaluated_count"] == 5
        assert data["total_count"] == 10


class TestGradingEndpoints:
    def test_post_set_reference_returns_200(self, client):
        payload = {
            "question_text": "What is the capital of France?",
            "answer": "The capital of France is Paris.",
        }
        response = client.post("/essay/set-reference", json=payload)
        assert response.status_code == 200
        assert "question_id" in response.json()

    def test_post_grade_batch_returns_202(self, client, mock_temporal_client):
        payload = {
            "items": [
                {
                    "question_id": "q_1",
                    "answer": "Student answer text",
                }
            ]
        }
        response = client.post("/essay/grade-batch", json=payload)
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "accepted"
        assert data["workflow_id"].startswith("batch-grading-")
        assert data["total_items"] == 1
        mock_temporal_client.start_workflow.assert_awaited_once()

    def test_get_grade_batch_status_and_result(self, client, mock_temporal_client):
        mock_temporal_client.get_workflow_handle.return_value.query = AsyncMock(
            return_value=SimpleNamespace(
                status="grading",
                graded_count=1,
                total_items=2,
                error=None,
            )
        )
        status_resp = client.get("/essay/grade-batch/batch-grading-123/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["graded_count"] == 1

        result_resp = client.get("/essay/grade-batch/batch-grading-123/result")
        assert result_resp.status_code == 200
        assert isinstance(result_resp.json()["results"], list)
        assert len(result_resp.json()["results"]) == 1


class TestVectorDBEndpoints:
    def test_post_search_returns_200(self, client):
        payload = {
            "query": "test query",
            "rewrite_mode": "lecture_search",
            "limit": 5,
        }
        response = client.post(f"/vdb/{TEST_COLLECTION_NAME}/search", json=payload)
        assert response.status_code == 200

    def test_get_collection_info_returns_200(self, client):
        response = client.get(f"/vdb/{TEST_COLLECTION_NAME}/info")
        assert response.status_code == 200
        assert response.json()["collection_name"] == TEST_COLLECTION_NAME

    def test_get_collection_chunks_returns_200(self, client):
        response = client.get(f"/vdb/{TEST_COLLECTION_NAME}/chunks?page=1&limit=10")
        assert response.status_code == 200
        data = response.json()
        assert "collection_name" in data
        assert "chunks" in data
        assert isinstance(data["chunks"], list)

    def test_delete_collection_returns_200(self, client, mock_temporal_client):
        response = client.delete(f"/vdb/{TEST_COLLECTION_NAME}")
        assert response.status_code == 200
        data = response.json()
        assert data["collection_name"] == TEST_COLLECTION_NAME
        assert data["deleted"] is True
        mock_temporal_client.execute_workflow.assert_awaited_once()


class TestSessionEndpoints:
    def test_post_start_session_returns_200(self, client, mock_session_service):
        response = client.post(f"/session/{TEST_USER_ID}/{TEST_SESSION_ID}/start")
        assert response.status_code == 200
        assert "cache_key" in response.json()

    def test_post_end_session_returns_200(self, client, mock_temporal_client):
        response = client.post(f"/session/{TEST_USER_ID}/{TEST_SESSION_ID}/end")
        assert response.status_code == 200
        assert response.json()["summary"] == "Session ended summary"
        assert response.json()["vdb_record_id"] == "vdb_1"
        mock_temporal_client.execute_workflow.assert_awaited_once()

    def test_delete_session_returns_200(self, client, mock_temporal_client):
        response = client.delete(f"/session/{TEST_USER_ID}/{TEST_SESSION_ID}/delete")
        assert response.status_code == 200
        assert response.json()["deleted"] is True
        mock_temporal_client.execute_workflow.assert_awaited_once()

    def test_delete_user_sessions_returns_200(self, client, mock_temporal_client):
        response = client.delete(f"/user/{TEST_USER_ID}/sessions")
        assert response.status_code == 200
        assert response.json()["deleted"] is True
        mock_temporal_client.execute_workflow.assert_awaited_once()

    def test_delete_user_persona_returns_200(self, client, mock_temporal_client):
        response = client.delete(f"/user/{TEST_USER_ID}/persona")
        assert response.status_code == 200
        assert response.json()["deleted"] is True
        mock_temporal_client.execute_workflow.assert_awaited_once()
