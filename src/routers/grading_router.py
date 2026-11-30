from fastapi import APIRouter, Depends, status
from temporalio.client import Client, WorkflowFailureError
from temporalio.service import RPCError, RPCStatusCode

from core import Settings, get_settings
from core.app_exceptions import AppException
from core.request_dependencies import get_set_reference_service, get_temporal_client
from helpers.logger import get_logger
from schemas import (
    BatchGradingAcceptedResponse,
    BatchGradingRequest,
    BatchGradingResponse,
    BatchGradingStatusResponse,
    RefGradingRequest,
    RefGradingResponse,
)
from services.grading.set_reference import SetReferenceService
from temporal.client import query_workflow_status, raise_http_from_workflow_error
from temporal.constants import batch_grading_wf_id
from temporal.grading.schemas import BatchGradingWorkflowInput
from temporal.grading.workflow import BatchGradingWorkflow

logger = get_logger(__name__)

grading_route = APIRouter(
    prefix="/essay",
    tags=["essay grading"],
)


@grading_route.post(
    "/set-reference",
    summary="Set reference answer",
    description="Accepts the reference answer for later grading.",
    response_model=RefGradingResponse,
)
async def set_reference_answer(
    payload: RefGradingRequest,
    store_ref_service: SetReferenceService = Depends(get_set_reference_service),
) -> RefGradingResponse:
    return await store_ref_service.store_reference(payload)


@grading_route.post(
    "/grade-batch",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Grade multiple student answers",
    description="Dispatches a durable Temporal workflow to grade student answers against stored references.",
    response_model=BatchGradingAcceptedResponse,
)
async def grade_batch(
    payload: BatchGradingRequest,
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
) -> BatchGradingAcceptedResponse:
    workflow_id = batch_grading_wf_id()
    await temporal_client.start_workflow(
        BatchGradingWorkflow.run,
        BatchGradingWorkflowInput(items=payload.items, threshold=payload.threshold),
        id=workflow_id,
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return BatchGradingAcceptedResponse(
        status="accepted",
        workflow_id=workflow_id,
        total_items=len(payload.items),
    )


@grading_route.get(
    "/grade-batch/{workflow_id}/status",
    summary="Get batch grading workflow status",
    description="Queries Temporal for sub-batch grading progress.",
    response_model=BatchGradingStatusResponse,
)
async def get_grade_batch_status(
    workflow_id: str,
    temporal_client: Client = Depends(get_temporal_client),
) -> BatchGradingStatusResponse:
    progress, status_label = await query_workflow_status(
        temporal_client,
        workflow_id,
        BatchGradingWorkflow.get_progress,
        not_found_error=AppException(
            message=f"Grading workflow '{workflow_id}' was not found.",
            status_code=404,
            error_code="GRADING_WORKFLOW_NOT_FOUND",
            details={"workflow_id": workflow_id},
        ),
    )
    if progress is None:
        return BatchGradingStatusResponse(workflow_id=workflow_id, status=status_label)
    return BatchGradingStatusResponse(
        workflow_id=workflow_id,
        status=progress.status,
        graded_count=progress.graded_count,
        total_items=progress.total_items,
        error=progress.error,
    )


@grading_route.get(
    "/grade-batch/{workflow_id}/result",
    summary="Get batch grading results",
    description="Retrieves completed grading results for a batch grading workflow.",
    response_model=BatchGradingResponse,
)
async def get_grade_batch_result(
    workflow_id: str,
    temporal_client: Client = Depends(get_temporal_client),
) -> BatchGradingResponse:
    handle = temporal_client.get_workflow_handle(workflow_id)
    try:
        return await handle.result()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise AppException(
                message=f"Grading workflow '{workflow_id}' was not found.",
                status_code=404,
                error_code="GRADING_WORKFLOW_NOT_FOUND",
                details={"workflow_id": workflow_id},
            ) from exc
        raise
    except WorkflowFailureError as exc:
        raise_http_from_workflow_error(exc)
