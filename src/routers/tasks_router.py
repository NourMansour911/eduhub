from typing import Optional

from fastapi import APIRouter, Depends, Query, status

from core.request_dependencies import get_task_dispatch_service
from models.student_artifact_model import WorkflowType
from schemas.tasks_schema import (
    CourseQuizTaskRequest,
    DispatchedTaskResponse,
    StudentTaskListResponse,
    StudyPlanTaskRequest,
    TaskStatusResponse,
    WeaknessRemediationTaskRequest,
)
from services.tasks.task_dispatch_service import TaskDispatchService

tasks_route = APIRouter(
    prefix="/tasks",
    tags=["Student Tasks"],
)


@tasks_route.post(
    "/study-plan",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate personalized course study plan",
    description="Dispatches CourseStudyPlanWorkflow in Temporal and returns task tracking metadata.",
    response_model=DispatchedTaskResponse,
)
async def dispatch_study_plan(
    payload: StudyPlanTaskRequest,
    service: TaskDispatchService = Depends(get_task_dispatch_service),
) -> DispatchedTaskResponse:
    return await service.dispatch_study_plan(payload)


@tasks_route.post(
    "/quiz",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate personalized course mock quiz",
    description="Dispatches CourseQuizWorkflow in Temporal and returns task tracking metadata.",
    response_model=DispatchedTaskResponse,
)
async def dispatch_course_quiz(
    payload: CourseQuizTaskRequest,
    service: TaskDispatchService = Depends(get_task_dispatch_service),
) -> DispatchedTaskResponse:
    return await service.dispatch_course_quiz(payload)


@tasks_route.post(
    "/revision-pack",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Diagnose weaknesses and build focused revision pack",
    description="Dispatches WeaknessRemediationWorkflow in Temporal and returns task tracking metadata.",
    response_model=DispatchedTaskResponse,
)
async def dispatch_revision_pack(
    payload: WeaknessRemediationTaskRequest,
    service: TaskDispatchService = Depends(get_task_dispatch_service),
) -> DispatchedTaskResponse:
    return await service.dispatch_weakness_remediation(payload)


@tasks_route.get(
    "/student/{student_id}",
    summary="List student study tasks",
    description="Lists persisted study artifacts and workflow statuses for a student.",
    response_model=StudentTaskListResponse,
)
async def list_student_tasks(
    student_id: str,
    task_type: Optional[WorkflowType] = Query(default=None, description="Filter by task type"),
    limit: int = Query(default=20, ge=1, le=100, description="Maximum items to return"),
    service: TaskDispatchService = Depends(get_task_dispatch_service),
) -> StudentTaskListResponse:
    return await service.list_student_tasks(student_id=student_id, task_type=task_type, limit=limit)


@tasks_route.get(
    "/{workflow_id}",
    summary="Get student task status and result",
    description="Reads live progress from Temporal while active, or finalized result directly from MongoDB.",
    response_model=TaskStatusResponse,
)
async def get_task_status(
    workflow_id: str,
    service: TaskDispatchService = Depends(get_task_dispatch_service),
) -> TaskStatusResponse:
    return await service.get_task_status(workflow_id)
