from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from temporalio.client import Client

from core.settings import Settings
from helpers.logger import get_logger
from integrations.litellm_admin import LiteLLMAdminClient
from integrations.redis_provider import RedisProvider
from models.student_artifact_model import StudentArtifactModel, WorkflowType
from repositories.student_artifact_repo import StudentArtifactRepo
from schemas.tasks_schema import (
    CourseQuizTaskRequest,
    DispatchedTaskResponse,
    StudentTaskListResponse,
    StudyPlanTaskRequest,
    TaskStatusResponse,
    WeaknessRemediationTaskRequest,
)
from services.chatbot.agents.rag.retrieving.sql.sql_server_calling import SqlServerCalling
from services.tasks.task_exceptions import (
    CourseNotEnrolledError,
    TaskBudgetExhaustedError,
    TaskNotFoundError,
    TaskServiceException,
)
from temporal.client import query_workflow_status
from temporal.constants import (
    course_quiz_wf_id,
    study_plan_wf_id,
    weakness_remediation_wf_id,
)
from temporal.student_tasks.schemas import (
    CourseQuizWorkflowInput,
    StudyPlanWorkflowInput,
    WeaknessRemediationWorkflowInput,
)
from temporal.student_tasks.workflow import (
    CourseQuizWorkflow,
    CourseStudyPlanWorkflow,
    WeaknessRemediationWorkflow,
)

logger = get_logger(__name__)


class TaskDispatchService:
    def __init__(
        self,
        temporal_client: Optional[Client],
        student_artifact_repo: StudentArtifactRepo,
        sql_server_calling: SqlServerCalling,
        redis_provider: RedisProvider,
        litellm_admin: Optional[LiteLLMAdminClient],
        settings: Settings,
    ):
        self.temporal_client = temporal_client
        self.student_artifact_repo = student_artifact_repo
        self.sql_server_calling = sql_server_calling
        self.redis_provider = redis_provider
        self.litellm_admin = litellm_admin
        self.settings = settings

    async def _preflight_and_validate(
        self,
        student_id: str,
        course_id: str,
        session_id: Optional[str],
    ) -> Tuple[str, str]:
        if self.litellm_admin is not None:
            within_budget, spend, max_budget = await self.litellm_admin.check_user_budget(student_id)
            if not within_budget:
                raise TaskBudgetExhaustedError(
                    message=f"Monthly AI credit limit (${max_budget:.2f}) has been reached (spent ${spend:.4f}).",
                    details={"student_id": student_id, "spend": spend, "max_budget": max_budget},
                )

        user_plan = "free"
        if session_id:
            session_dto = await self.redis_provider.get_collection(user_id=student_id, session_id=session_id)
            if session_dto is not None and session_dto.plan:
                user_plan = session_dto.plan

        enrolled_courses = await self.sql_server_calling.get_student_courses(student_id)
        target_course_id = str(course_id).strip()
        matched_name: Optional[str] = None
        for course in enrolled_courses or []:
            c_id = str(course.get("course_id") or course.get("id") or "").strip()
            if c_id == target_course_id:
                matched_name = str(course.get("name") or course.get("course_name") or target_course_id)
                break

        if matched_name is None:
            raise CourseNotEnrolledError(
                message=f"Student '{student_id}' is not enrolled in course '{course_id}'.",
                details={"student_id": student_id, "course_id": course_id},
            )

        return matched_name, user_plan

    async def _dispatch_task(
        self,
        *,
        workflow_id: str,
        workflow_run: Any,
        workflow_input: Any,
        student_id: str,
        course_id: str,
        course_name: str,
        task_type: WorkflowType,
        request_params: Dict[str, Any],
        message: str,
    ) -> DispatchedTaskResponse:
        if self.temporal_client is None:
            raise TaskServiceException(
                message="Temporal client is not initialized.",
                details={"workflow_id": workflow_id, "task_type": task_type},
            )

        now = datetime.now(timezone.utc)
        artifact = StudentArtifactModel(
            workflow_id=workflow_id,
            student_id=student_id,
            course_id=course_id,
            course_name=course_name,
            task_type=task_type,
            status="queued",
            request_params=request_params,
            created_at=now,
            updated_at=now,
        )
        await self.student_artifact_repo.create_artifact(artifact)

        try:
            await self.temporal_client.start_workflow(
                workflow_run,
                workflow_input,
                id=workflow_id,
                task_queue=self.settings.TEMPORAL_TASK_QUEUE,
            )
        except Exception as exc:
            await self.student_artifact_repo.mark_failed(workflow_id, str(exc))
            raise TaskServiceException(
                message=f"Failed to start workflow '{workflow_id}': {exc}",
                details={"workflow_id": workflow_id, "task_type": task_type, "error": str(exc)},
            ) from exc

        logger.info("Dispatched student task workflow_id=%s type=%s course=%s", workflow_id, task_type, course_id)
        return DispatchedTaskResponse(
            workflow_id=workflow_id,
            task_type=task_type,
            status="queued",
            course_id=course_id,
            message=message,
        )

    async def dispatch_study_plan(self, req: StudyPlanTaskRequest) -> DispatchedTaskResponse:
        course_name, user_plan = await self._preflight_and_validate(
            student_id=req.student_id,
            course_id=req.course_id,
            session_id=req.session_id,
        )
        workflow_id = study_plan_wf_id(req.student_id, req.course_id)
        wf_input = StudyPlanWorkflowInput(
            workflow_id=workflow_id,
            student_id=req.student_id,
            course_id=req.course_id,
            course_name=course_name,
            goal=req.goal,
            days_available=req.days_available,
            hours_per_day=req.hours_per_day,
            session_id=req.session_id,
            user_plan=user_plan,
        )
        return await self._dispatch_task(
            workflow_id=workflow_id,
            workflow_run=CourseStudyPlanWorkflow.run,
            workflow_input=wf_input,
            student_id=req.student_id,
            course_id=req.course_id,
            course_name=course_name,
            task_type="study_plan",
            request_params=req.model_dump(mode="json"),
            message=f"Started building your {req.days_available}-day study plan for {course_name}.",
        )

    async def dispatch_course_quiz(self, req: CourseQuizTaskRequest) -> DispatchedTaskResponse:
        course_name, user_plan = await self._preflight_and_validate(
            student_id=req.student_id,
            course_id=req.course_id,
            session_id=req.session_id,
        )
        workflow_id = course_quiz_wf_id(req.student_id, req.course_id)
        wf_input = CourseQuizWorkflowInput(
            workflow_id=workflow_id,
            student_id=req.student_id,
            course_id=req.course_id,
            course_name=course_name,
            lecture_ids=req.lecture_ids,
            num_questions=req.num_questions,
            difficulty=req.difficulty,
            question_types=req.question_types,
            focus_topics=req.focus_topics,
            session_id=req.session_id,
            user_plan=user_plan,
        )
        return await self._dispatch_task(
            workflow_id=workflow_id,
            workflow_run=CourseQuizWorkflow.run,
            workflow_input=wf_input,
            student_id=req.student_id,
            course_id=req.course_id,
            course_name=course_name,
            task_type="course_quiz",
            request_params=req.model_dump(mode="json"),
            message=f"Started generating a {req.num_questions}-question {req.difficulty} quiz for {course_name}.",
        )

    async def dispatch_weakness_remediation(self, req: WeaknessRemediationTaskRequest) -> DispatchedTaskResponse:
        course_name, user_plan = await self._preflight_and_validate(
            student_id=req.student_id,
            course_id=req.course_id,
            session_id=req.session_id,
        )
        workflow_id = weakness_remediation_wf_id(req.student_id, req.course_id)
        wf_input = WeaknessRemediationWorkflowInput(
            workflow_id=workflow_id,
            student_id=req.student_id,
            course_id=req.course_id,
            course_name=course_name,
            focus_area=req.focus_area,
            session_id=req.session_id,
            user_plan=user_plan,
        )
        return await self._dispatch_task(
            workflow_id=workflow_id,
            workflow_run=WeaknessRemediationWorkflow.run,
            workflow_input=wf_input,
            student_id=req.student_id,
            course_id=req.course_id,
            course_name=course_name,
            task_type="weakness_remediation",
            request_params=req.model_dump(mode="json"),
            message=f"Started analyzing your study history and building a focused revision pack for {course_name}.",
        )

    async def get_task_status(self, workflow_id: str) -> TaskStatusResponse:
        artifact = await self.student_artifact_repo.get_by_workflow_id(workflow_id)
        if artifact is None:
            raise TaskNotFoundError(
                message=f"Student task '{workflow_id}' was not found.",
                details={"workflow_id": workflow_id},
            )

        progress_dict: Optional[Dict[str, Any]] = None
        if artifact.status in ("queued", "running") and self.temporal_client is not None:
            query_map = {
                "study_plan": CourseStudyPlanWorkflow.get_progress,
                "course_quiz": CourseQuizWorkflow.get_progress,
                "weakness_remediation": WeaknessRemediationWorkflow.get_progress,
            }
            query_fn = query_map.get(artifact.task_type)
            if query_fn is not None:
                try:
                    progress, status_label = await query_workflow_status(
                        self.temporal_client,
                        workflow_id,
                        query_fn,
                        not_found_error=TaskNotFoundError(
                            message=f"Workflow '{workflow_id}' was not found in Temporal.",
                            details={"workflow_id": workflow_id},
                        ),
                    )
                    if progress is not None:
                        progress_dict = (
                            progress.model_dump(mode="json")
                            if hasattr(progress, "model_dump")
                            else dict(progress)
                        )
                    else:
                        progress_dict = {"stage": status_label}
                except Exception as exc:
                    logger.warning("Progress query skipped for workflow_id=%s: %s", workflow_id, exc)

        return TaskStatusResponse(
            workflow_id=artifact.workflow_id,
            task_type=artifact.task_type,
            status=artifact.status,
            progress=progress_dict,
            result=artifact.result,
            error_message=artifact.error_message,
            created_at=artifact.created_at,
            completed_at=artifact.completed_at,
        )

    async def list_student_tasks(
        self,
        student_id: str,
        task_type: Optional[WorkflowType] = None,
        limit: int = 20,
    ) -> StudentTaskListResponse:
        items = await self.student_artifact_repo.list_by_student(
            student_id=student_id,
            task_type=task_type,
            limit=limit,
        )
        return StudentTaskListResponse(items=items)
