from typing import Any, Awaitable, Dict, List, Optional

from helpers.logger import get_chatbot_logger
from schemas.tasks_schema import (
    CourseQuizTaskRequest,
    DispatchedTaskResponse,
    StudyPlanTaskRequest,
    WeaknessRemediationTaskRequest,
)
from services.tasks.task_dispatch_service import TaskDispatchService
from services.tasks.task_exceptions import (
    CourseNotEnrolledError,
    TaskBudgetExhaustedError,
    TaskValidationError,
)
from ..states import FailureInfo, StepOutput

logger = get_chatbot_logger(__name__)


class WorkflowTools:
    def __init__(self, task_dispatch_service: TaskDispatchService):
        self.task_dispatch_service = task_dispatch_service
        self.source = "temporal"

    async def _run_dispatch(
        self,
        *,
        step_id: str,
        tool_name: str,
        tool_args: Dict[str, Any],
        dispatch_coro: Awaitable[DispatchedTaskResponse],
    ) -> StepOutput:
        try:
            dispatched = await dispatch_coro
            return StepOutput(
                step_id=step_id,
                source=self.source,
                tool_name=tool_name,
                tool_args=tool_args,
                content=dispatched.model_dump(mode="json"),
                failure_info=None,
            )
        except (TaskBudgetExhaustedError, CourseNotEnrolledError, TaskValidationError) as exc:
            logger.warning("[WorkflowTools] %s domain failure: %s", tool_name, exc.message)
            return StepOutput(
                step_id=step_id,
                source=self.source,
                tool_name=tool_name,
                tool_args=tool_args,
                content={},
                failure_info=FailureInfo(
                    message=exc.message,
                    clarification_message=exc.message,
                    explanation=f"{exc.message} Replanning will NOT help. Immediately route to clarification.",
                ),
            )
        except Exception as exc:
            logger.error("[WorkflowTools] %s unexpected error: %s", tool_name, exc)
            return StepOutput(
                step_id=step_id,
                source=self.source,
                tool_name=tool_name,
                tool_args=tool_args,
                content={},
                failure_info=FailureInfo(
                    message="Unable to start background study workflow right now.",
                    clarification_message="I could not start that background study workflow right now. Please try again shortly.",
                    explanation=f"Background dispatch error: {exc}. Replanning will NOT help. Immediately route to clarification.",
                ),
            )

    async def dispatch_course_study_plan_workflow(
        self,
        step_id: str,
        student_id: str,
        course_id: str,
        goal: str,
        days_available: int,
        hours_per_day: Optional[float] = None,
        session_id: Optional[str] = None,
    ) -> StepOutput:
        req = StudyPlanTaskRequest(
            student_id=student_id,
            course_id=course_id,
            goal=goal,
            days_available=int(days_available),
            hours_per_day=float(hours_per_day) if hours_per_day is not None else None,
            session_id=session_id,
        )
        return await self._run_dispatch(
            step_id=step_id,
            tool_name="dispatch_course_study_plan_workflow",
            tool_args=req.model_dump(mode="json"),
            dispatch_coro=self.task_dispatch_service.dispatch_study_plan(req),
        )

    async def dispatch_course_quiz_workflow(
        self,
        step_id: str,
        student_id: str,
        course_id: str,
        num_questions: int,
        difficulty: str,
        question_types: List[str],
        focus_topics: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> StepOutput:
        req = CourseQuizTaskRequest(
            student_id=student_id,
            course_id=course_id,
            num_questions=int(num_questions),
            difficulty=difficulty,
            question_types=list(question_types),
            focus_topics=focus_topics,
            session_id=session_id,
        )
        return await self._run_dispatch(
            step_id=step_id,
            tool_name="dispatch_course_quiz_workflow",
            tool_args=req.model_dump(mode="json"),
            dispatch_coro=self.task_dispatch_service.dispatch_course_quiz(req),
        )

    async def dispatch_weakness_remediation_workflow(
        self,
        step_id: str,
        student_id: str,
        course_id: str,
        focus_area: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> StepOutput:
        req = WeaknessRemediationTaskRequest(
            student_id=student_id,
            course_id=course_id,
            focus_area=focus_area,
            session_id=session_id,
        )
        return await self._run_dispatch(
            step_id=step_id,
            tool_name="dispatch_weakness_remediation_workflow",
            tool_args=req.model_dump(mode="json"),
            dispatch_coro=self.task_dispatch_service.dispatch_weakness_remediation(req),
        )
