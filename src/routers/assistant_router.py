import json

from fastapi import APIRouter, Body, Depends, Path, status
from fastapi.responses import Response, StreamingResponse
from temporalio.client import Client

from core import Settings, get_settings
from core.app_exceptions import AppException
from helpers.logger import get_logger
from schemas import SummarizeRequest, SummarizeResponse
from schemas.assistant_schema import (
	ChatRequest,
	ChatResponse,
	RunRAGEvalAcceptedResponse,
	RunRAGEvalRequest,
	RunRAGEvalStatusResponse,
)
from services.summarize.summarize_service import SummarizeService
from services.chatbot.chatbot_service import ChatbotService
from core.request_dependencies import (
	get_chatbot_service,
	get_summarize_service,
	get_temporal_client,
)
from temporal.client import query_workflow_status
from temporal.constants import rag_eval_wf_id
from temporal.evaluation.schemas import RAGEvalWorkflowInput
from temporal.evaluation.workflow import RAGEvalWorkflow

logger = get_logger(__name__)

assistant_route = APIRouter(
	prefix="/assistant",
	tags=["Assistant"],
)



@assistant_route.post(
	"/summarize",
	summary="Summarize a lecture",
	description="Generate a summary for a lecture by lecture_id and requested length level (0,1,2).",
	response_model=SummarizeResponse,
)
async def summarize(
	payload: SummarizeRequest,
	service: SummarizeService = Depends(get_summarize_service),
) -> SummarizeResponse:
	output_text = await service.get_summary(payload.lecture_id, payload.length)
	return SummarizeResponse(summary=output_text)



@assistant_route.post(
    "/chat/{user_id}/{session_id}",
    summary="Chat with project files",
    description="Starts a retrieval-augmented chat session over the selected project's files.",
    response_description="Chat answer payload.",
    response_model=ChatResponse
)
async def chat(
    chat_request: ChatRequest,
    session_id: str = Path(..., description="Session identifier used for memory and trace metadata."),
    user_id: str = Path(..., description="User identifier used for memory and trace metadata."),
	service: ChatbotService = Depends(get_chatbot_service),
):
	response_obj = await service.chat(chat_request, user_id, session_id)
	response_data = response_obj.model_dump() if hasattr(response_obj, "model_dump") else response_obj
	raw_json = json.dumps(
		response_data,
		ensure_ascii=False,
	)
	return Response(
		content=raw_json,
		media_type="application/json",
	)


@assistant_route.post(
    "/chat/{user_id}/{session_id}/stream",
    summary="Stream chat with project files",
    description="Starts a real-time streaming chat session over the selected project's files.",
)
async def chat_stream(
    chat_request: ChatRequest,
    session_id: str = Path(..., description="Session identifier used for memory and trace metadata."),
    user_id: str = Path(..., description="User identifier used for memory and trace metadata."),
	service: ChatbotService = Depends(get_chatbot_service),
):
	return StreamingResponse(
		service.chat_stream(chat_request, user_id, session_id),
		media_type="text/event-stream",
		headers={
			"Cache-Control": "no-cache",
			"Connection": "keep-alive",
			"X-Accel-Buffering": "no",
		}
	)


@assistant_route.post(
	"/evaluations/run",
	status_code=status.HTTP_202_ACCEPTED,
	summary="Trigger RAG evaluation batch",
	description="Dispatches RAGEvalWorkflow to evaluate unevaluated chat sessions using LLM-as-a-Judge.",
	response_model=RunRAGEvalAcceptedResponse,
)
async def run_rag_evaluations(
	payload: RunRAGEvalRequest = Body(default_factory=RunRAGEvalRequest),
	temporal_client: Client = Depends(get_temporal_client),
	settings: Settings = Depends(get_settings),
) -> RunRAGEvalAcceptedResponse:
	workflow_id = rag_eval_wf_id()
	await temporal_client.start_workflow(
		RAGEvalWorkflow.run,
		RAGEvalWorkflowInput(limit=payload.limit),
		id=workflow_id,
		task_queue=settings.TEMPORAL_TASK_QUEUE,
	)
	return RunRAGEvalAcceptedResponse(status="accepted", workflow_id=workflow_id)


@assistant_route.get(
	"/evaluations/{workflow_id}/status",
	summary="Get RAG evaluation workflow status",
	description="Queries Temporal for live progress of a RAG evaluation batch run.",
	response_model=RunRAGEvalStatusResponse,
)
async def get_rag_evaluation_status(
	workflow_id: str,
	temporal_client: Client = Depends(get_temporal_client),
) -> RunRAGEvalStatusResponse:
	progress, status_label = await query_workflow_status(
		temporal_client,
		workflow_id,
		RAGEvalWorkflow.get_progress,
		not_found_error=AppException(
			message=f"Evaluation workflow '{workflow_id}' was not found.",
			status_code=404,
			error_code="EVAL_WORKFLOW_NOT_FOUND",
			details={"workflow_id": workflow_id},
		),
	)
	if progress is None:
		return RunRAGEvalStatusResponse(workflow_id=workflow_id, status=status_label)
	return RunRAGEvalStatusResponse(
		workflow_id=workflow_id,
		status=progress.status,
		evaluated_count=progress.evaluated_count,
		failed_count=progress.failed_count,
		total_count=progress.total_count,
		error=progress.error,
	)



