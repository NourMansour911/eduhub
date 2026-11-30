from fastapi import APIRouter, Depends, Path
from temporalio.client import Client

from core import Settings, get_settings
from core.request_dependencies import get_session_service, get_temporal_client
from helpers.logger import get_logger
from schemas.assistant_schema import DeletePersonaResponse
from schemas.session_schema import (
    DeleteUserSessionsResponse,
    UpdateUserPlanRequest,
    UpdateUserPlanResponse,
)
from services.session.session_service import SessionService
from temporal.client import execute_durable_workflow
from temporal.constants import delete_session_wf_id
from temporal.session.schemas import (
    DeleteSessionDataWorkflowInput,
    DeleteSessionDataWorkflowResult,
)
from temporal.session.workflow import DeleteSessionDataWorkflow

logger = get_logger(__name__)

user_route = APIRouter(
    prefix="/user/{user_id}",
    tags=["User"],
)


@user_route.delete(
    "/sessions",
    summary="Delete all sessions for a user",
    description=(
        "Durably deletes all archived session vectors for a user from the vector database. "
        "Blocked if the user has any active session."
    ),
    response_model=DeleteUserSessionsResponse,
)
async def delete_user_sessions(
    user_id: str = Path(..., description="User identifier whose sessions will be deleted."),
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
):
    result: DeleteSessionDataWorkflowResult = await execute_durable_workflow(
        temporal_client,
        DeleteSessionDataWorkflow.run,
        DeleteSessionDataWorkflowInput(scope="user_sessions", user_id=user_id),
        workflow_id=delete_session_wf_id("user_sessions", user_id),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return DeleteUserSessionsResponse(
        user_id=result.user_id,
        deleted=result.deleted,
        message=result.message,
    )


@user_route.delete(
    "/persona",
    summary="Delete student persona",
    description=(
        "Durably deletes the stored persona for a given user from MongoDB. "
        "Blocked if the user has any active session."
    ),
    response_model=DeletePersonaResponse,
)
async def delete_persona(
    user_id: str = Path(..., description="User identifier whose persona will be deleted."),
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
):
    result: DeleteSessionDataWorkflowResult = await execute_durable_workflow(
        temporal_client,
        DeleteSessionDataWorkflow.run,
        DeleteSessionDataWorkflowInput(scope="user_persona", user_id=user_id),
        workflow_id=delete_session_wf_id("user_persona", user_id),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return DeletePersonaResponse(
        user_id=result.user_id,
        deleted=result.deleted,
        message=result.message,
    )


@user_route.patch(
    "/plan",
    summary="Update student plan tier",
    description=(
        "Updates the user's subscription plan (free, standard, premium). "
        "Immediately syncs with LiteLLM database budget limits and updates all active Redis sessions on-the-fly."
    ),
    response_model=UpdateUserPlanResponse,
)
async def update_user_plan(
    payload: UpdateUserPlanRequest,
    user_id: str = Path(..., description="User identifier whose plan is being updated."),
    session_service: SessionService = Depends(get_session_service),
):
    return await session_service.update_user_plan(user_id=user_id, plan=payload.plan)
