from fastapi import APIRouter, Depends, status
from temporalio.client import Client
from temporalio.exceptions import WorkflowAlreadyStartedError

from core import Settings, get_settings
from core.app_exceptions import AppException
from core.request_dependencies import get_lecture_service, get_temporal_client
from helpers.logger import get_logger
from models import LectureModel
from schemas import (
    DeleteLectureResponse,
    LectureListResponse,
    LectureStatusResponse,
    LectureStoreAcceptedResponse,
    LectureStoreRequest,
)
from services.lectures.lecture_exceptions import LectureNotFoundError
from services.lectures.lecture_service import LectureService
from temporal.client import execute_durable_workflow, query_workflow_status
from temporal.constants import delete_lecture_wf_id, store_lecture_wf_id
from temporal.lecture.schemas import (
    DeleteLectureWorkflowInput,
    DeleteLectureWorkflowResult,
    StoreLectureWorkflowInput,
)
from temporal.lecture.workflow import DeleteLectureWorkflow, StoreLectureWorkflow

logger = get_logger(__name__)

lecture_route = APIRouter(
    prefix="/lectures",
    tags=["Lectures"],
)


@lecture_route.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Store lecture",
    description="Dispatches a durable Temporal workflow to parse, index, summarize, and store a lecture.",
    response_model=LectureStoreAcceptedResponse,
)
async def store_lecture(
    payload: LectureStoreRequest,
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
) -> LectureStoreAcceptedResponse:
    workflow_id = store_lecture_wf_id(payload.lecture_id)
    wf_input = StoreLectureWorkflowInput(**payload.model_dump())
    try:
        await temporal_client.start_workflow(
            StoreLectureWorkflow.run,
            wf_input,
            id=workflow_id,
            task_queue=settings.TEMPORAL_TASK_QUEUE,
        )
    except WorkflowAlreadyStartedError as exc:
        raise AppException(
            message=f"Lecture '{payload.lecture_id}' is already being processed.",
            status_code=409,
            error_code="LECTURE_ALREADY_PROCESSING",
            details={"lecture_id": payload.lecture_id, "workflow_id": workflow_id},
        ) from exc

    return LectureStoreAcceptedResponse(
        status="accepted",
        lecture_id=payload.lecture_id,
        workflow_id=workflow_id,
    )


@lecture_route.get(
    "/{lecture_id}/status",
    summary="Get lecture ingestion status",
    description="Queries Temporal for the current ingestion stage of a lecture.",
    response_model=LectureStatusResponse,
)
async def get_lecture_status(
    lecture_id: str,
    temporal_client: Client = Depends(get_temporal_client),
) -> LectureStatusResponse:
    workflow_id = store_lecture_wf_id(lecture_id)
    wf_status, status_label = await query_workflow_status(
        temporal_client,
        workflow_id,
        StoreLectureWorkflow.get_status,
        not_found_error=LectureNotFoundError(details={"lecture_id": lecture_id, "workflow_id": workflow_id}),
    )
    if wf_status is None:
        return LectureStatusResponse(
            lecture_id=lecture_id,
            workflow_id=workflow_id,
            status=status_label,
            stage=status_label,
        )
    return LectureStatusResponse(
        lecture_id=lecture_id,
        workflow_id=workflow_id,
        status=wf_status.status,
        stage=wf_status.stage,
        chunks_count=wf_status.chunks_count,
        vdb_indexed=wf_status.vdb_indexed,
        error=wf_status.error,
    )


@lecture_route.get(
    "/{lecture_id}",
    summary="Get lecture by lecture_id",
    description="Returns a lecture document using lecture_id.",
    response_model=LectureModel,
)
async def get_lecture(
    lecture_id: str,
    service: LectureService = Depends(get_lecture_service),
) -> LectureModel:
    return await service.get_lecture(lecture_id)


@lecture_route.get(
    "/course/{course_id}",
    summary="List lectures by course",
    description="Returns all lectures for a course_id.",
    response_model=LectureListResponse,
)
async def get_lectures_by_course(
    course_id: str,
    service: LectureService = Depends(get_lecture_service),
) -> LectureListResponse:
    return await service.get_lectures_by_course(course_id)


@lecture_route.delete(
    "/{lecture_id}",
    summary="Delete lecture by lecture_id",
    description="Durably deletes a lecture from MongoDB and Qdrant with Saga rollback compensation.",
    response_model=DeleteLectureResponse,
)
async def delete_lecture(
    lecture_id: str,
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
) -> DeleteLectureResponse:
    result: DeleteLectureWorkflowResult = await execute_durable_workflow(
        temporal_client,
        DeleteLectureWorkflow.run,
        DeleteLectureWorkflowInput(scope="lecture", target_id=lecture_id),
        workflow_id=delete_lecture_wf_id("lecture", lecture_id),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return DeleteLectureResponse(deleted_count=result.deleted_count)


@lecture_route.delete(
    "/course/{course_id}",
    summary="Delete lectures by course_id",
    description="Durably deletes all course lectures from MongoDB and Qdrant with Saga rollback compensation.",
    response_model=DeleteLectureResponse,
)
async def delete_lectures_by_course(
    course_id: str,
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
) -> DeleteLectureResponse:
    result: DeleteLectureWorkflowResult = await execute_durable_workflow(
        temporal_client,
        DeleteLectureWorkflow.run,
        DeleteLectureWorkflowInput(scope="course", target_id=course_id),
        workflow_id=delete_lecture_wf_id("course", course_id),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return DeleteLectureResponse(deleted_count=result.deleted_count)
