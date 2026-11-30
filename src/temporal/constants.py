from datetime import timedelta
from uuid import uuid4

from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from services.chatbot.chatbot_exceptions import ChatbotValidationError
from services.grading.grading_exceptions import (
    InvalidReferenceAnswerError,
    InvalidStudentAnswerError,
    ReferenceAnswerNotFoundError,
)
from services.lectures.lecture_exceptions import (
    LectureConflictError,
    LectureNotFoundError,
    LectureValidationError,
)
from services.service_exceptions import NotFoundError, ServiceException, ValidationError
from services.session.session_exceptions import (
    SessionNotFoundError,
    SessionProcessingError,
    SessionValidationError,
)
from services.tasks.task_exceptions import (
    CourseNotEnrolledError,
    InsufficientCourseDataError,
    TaskBudgetExhaustedError,
    TaskNotFoundError,
    TaskValidationError,
)

RAG_EVAL_SCHEDULE_ID = "rag-eval-schedule"
MAX_CONCURRENT_LECTURE_ACTIVITIES = 3

FAST_DB_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=1.5,
    maximum_interval=timedelta(seconds=5),
    maximum_attempts=3,
)

EXTERNAL_FETCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=15),
    maximum_attempts=3,
)

OCR_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
    maximum_attempts=3,
)

VDB_EMBED_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
    maximum_attempts=3,
)

VDB_SEARCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=3),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=3,
)

VDB_DELETE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
)

# Worker LLMs run with max_retries=0 so Temporal owns retry backoff cleanly
LLM_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=45),
    maximum_attempts=4,
)

HEAVY_LLM_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
    maximum_attempts=3,
)

SAGA_COMPENSATION_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
)

_ALWAYS_NON_RETRYABLE_TYPES = (
    ValidationError,
    NotFoundError,
    LectureValidationError,
    LectureNotFoundError,
    LectureConflictError,
    SessionValidationError,
    SessionNotFoundError,
    ReferenceAnswerNotFoundError,
    InvalidReferenceAnswerError,
    InvalidStudentAnswerError,
    ChatbotValidationError,
    TaskValidationError,
    TaskBudgetExhaustedError,
    CourseNotEnrolledError,
    TaskNotFoundError,
    InsufficientCourseDataError,
)

_FATAL_HTTP_STATUS_CODES = {400, 401, 402, 403, 404, 422}


def store_lecture_wf_id(lecture_id: str) -> str:
    return f"store-lecture-{lecture_id}"


def delete_lecture_wf_id(scope: str, target_id: str) -> str:
    return f"delete-{scope}-{target_id}"


def end_session_wf_id(user_id: str, session_id: str) -> str:
    return f"end-session-{user_id}-{session_id}"


def delete_session_wf_id(scope: str, target_id: str) -> str:
    return f"delete-session-{scope}-{target_id}"


def delete_collection_wf_id(collection_name: str) -> str:
    return f"delete-collection-{collection_name}"


def batch_grading_wf_id() -> str:
    return f"batch-grading-{uuid4().hex}"


def persona_summary_wf_id(user_id: str, session_id: str) -> str:
    return f"persona-summary-{user_id}-{session_id}-{uuid4().hex[:8]}"


def rag_eval_wf_id() -> str:
    return f"rag-eval-{uuid4().hex}"


def study_plan_wf_id(student_id: str, course_id: str) -> str:
    return f"study-plan:{student_id}:{course_id}:{uuid4().hex[:8]}"


def course_quiz_wf_id(student_id: str, course_id: str) -> str:
    return f"course-quiz:{student_id}:{course_id}:{uuid4().hex[:8]}"


def weakness_remediation_wf_id(student_id: str, course_id: str) -> str:
    return f"weakness-remediation:{student_id}:{course_id}:{uuid4().hex[:8]}"


def _extract_status_code(exc: BaseException) -> int | None:
    direct = getattr(exc, "status_code", None)
    if isinstance(direct, int):
        return direct
    response = getattr(exc, "response", None)
    if response is not None:
        resp_code = getattr(response, "status_code", None)
        if isinstance(resp_code, int):
            return resp_code
    return None


def is_non_retryable_domain_error(exc: BaseException) -> bool:
    visited: set[int] = set()
    queue: list[BaseException] = [exc]
    while queue:
        current = queue.pop(0)
        if id(current) in visited:
            continue
        visited.add(id(current))

        if isinstance(current, _ALWAYS_NON_RETRYABLE_TYPES):
            return True
        if isinstance(current, SessionProcessingError) and isinstance(current.details, dict):
            if current.details.get("reason") in (
                "session_is_active",
                "user_has_active_sessions",
                "active_sessions_exist",
            ):
                return True

        status_code = _extract_status_code(current)
        if status_code in _FATAL_HTTP_STATUS_CODES:
            return True

        cause = getattr(current, "__cause__", None)
        if isinstance(cause, BaseException):
            queue.append(cause)
        context = getattr(current, "__context__", None)
        if isinstance(context, BaseException):
            queue.append(context)

    return False


def to_temporal_error(exc: Exception) -> ApplicationError:
    non_retryable = is_non_retryable_domain_error(exc)
    if isinstance(exc, ServiceException):
        payload = {
            "status_code": exc.status_code,
            "error_code": exc.error_code,
            "details": exc.details,
        }
        return ApplicationError(
            exc.message,
            payload,
            type=type(exc).__name__,
            non_retryable=non_retryable,
        )
    return ApplicationError(
        str(exc),
        type=type(exc).__name__,
        non_retryable=non_retryable,
    )
