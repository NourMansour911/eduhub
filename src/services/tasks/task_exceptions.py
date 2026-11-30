from typing import Any, Optional

from services.service_exceptions import ServiceException


class TaskServiceException(ServiceException):
    def __init__(
        self,
        message: str = "Student task operation failed",
        details: Optional[dict[str, Any]] = None,
        status_code: int = 500,
        error_code: str = "TASK_SERVICE_ERROR",
    ):
        super().__init__(
            message=message,
            details=details,
            status_code=status_code,
            error_code=error_code,
        )


class TaskValidationError(TaskServiceException):
    def __init__(
        self,
        message: str = "Invalid student task request",
        details: Optional[dict[str, Any]] = None,
    ):
        super().__init__(
            message=message,
            details=details,
            status_code=400,
            error_code="TASK_VALIDATION_ERROR",
        )


class TaskBudgetExhaustedError(TaskServiceException):
    def __init__(
        self,
        message: str = "Monthly AI credit budget has been exhausted.",
        details: Optional[dict[str, Any]] = None,
    ):
        super().__init__(
            message=message,
            details=details,
            status_code=402,
            error_code="TASK_BUDGET_EXHAUSTED",
        )


class CourseNotEnrolledError(TaskServiceException):
    def __init__(
        self,
        message: str = "Student is not enrolled in the requested course.",
        details: Optional[dict[str, Any]] = None,
    ):
        super().__init__(
            message=message,
            details=details,
            status_code=403,
            error_code="COURSE_NOT_ENROLLED",
        )


class TaskNotFoundError(TaskServiceException):
    def __init__(
        self,
        message: str = "Requested student task workflow was not found.",
        details: Optional[dict[str, Any]] = None,
    ):
        super().__init__(
            message=message,
            details=details,
            status_code=404,
            error_code="TASK_NOT_FOUND",
        )


class InsufficientCourseDataError(TaskServiceException):
    def __init__(
        self,
        message: str = "Insufficient ingested course material to run this task.",
        details: Optional[dict[str, Any]] = None,
    ):
        super().__init__(
            message=message,
            details=details,
            status_code=422,
            error_code="INSUFFICIENT_COURSE_DATA",
        )
