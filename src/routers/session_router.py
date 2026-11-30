from fastapi import APIRouter, Depends, Path
from temporalio.client import Client

from core import Settings, get_settings
from core.request_dependencies import get_session_service, get_temporal_client
from helpers.logger import get_logger
from schemas.session_schema import (
    DeleteSessionResponse,
    SessionEndResponse,
    SessionRequest,
    SessionStartResponse,
)
from services.session.session_service import SessionService
from temporal.client import execute_durable_workflow
from temporal.constants import delete_session_wf_id, end_session_wf_id
from temporal.session.schemas import (
    DeleteSessionDataWorkflowInput,
    DeleteSessionDataWorkflowResult,
    EndSessionWorkflowInput,
    EndSessionWorkflowResult,
)
from temporal.session.workflow import DeleteSessionDataWorkflow, EndSessionWorkflow

logger = get_logger(__name__)

session_route = APIRouter(
    prefix="/session/{user_id}/{session_id}",
    tags=["Sessions"],
)


@session_route.post(
    "/start",
    summary="Start session",
    description="Starts a session for a user and session identifier.",
    response_description="Session start payload.",
    response_model=SessionStartResponse,
)
async def start_session(
    user_id: str = Path(..., description="User identifier for the session."),
    session_id: str = Path(..., description="Session identifier."),
    session_service: SessionService = Depends(get_session_service),
):
    return await session_service.start_session(
        request=SessionRequest(user_id=user_id, session_id=session_id),
    )


@session_route.post(
    "/end",
    summary="End session",
    description="Durably archives a session to Qdrant and MongoDB before clearing Redis.",
    response_description="Session end payload.",
    response_model=SessionEndResponse,
)
async def end_session(
    user_id: str = Path(..., description="User identifier for the session."),
    session_id: str = Path(..., description="Session identifier."),
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
):
    result: EndSessionWorkflowResult = await execute_durable_workflow(
        temporal_client,
        EndSessionWorkflow.run,
        EndSessionWorkflowInput(user_id=user_id, session_id=session_id),
        workflow_id=end_session_wf_id(user_id, session_id),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return SessionEndResponse(
        summary=result.summary,
        vdb_record_id=result.vdb_record_id,
    )


@session_route.delete(
    "/delete",
    summary="Delete session from vector database",
    description=(
        "Durably deletes archived session vectors from the vector database. "
        "Blocked if the session is currently active."
    ),
    response_model=DeleteSessionResponse,
)
async def delete_session(
    user_id: str = Path(..., description="User identifier for the session."),
    session_id: str = Path(..., description="Session identifier."),
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
):
    result: DeleteSessionDataWorkflowResult = await execute_durable_workflow(
        temporal_client,
        DeleteSessionDataWorkflow.run,
        DeleteSessionDataWorkflowInput(
            scope="session_vectors",
            user_id=user_id,
            session_id=session_id,
        ),
        workflow_id=delete_session_wf_id("session_vectors", f"{user_id}-{session_id}"),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return DeleteSessionResponse(
        user_id=result.user_id,
        session_id=session_id,
        deleted=result.deleted,
        message=result.message,
    )
