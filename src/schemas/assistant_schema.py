from typing import List, Optional

from pydantic import BaseModel, Field

from helpers.utils import CleanMarkdownStr
from schemas.tasks_schema import DispatchedTaskResponse


class SummarizeRequest(BaseModel):
    lecture_id: str = Field(..., description="Lecture identifier to summarize")
    length: int = Field(..., ge=0, le=2, description="Summary length level: 0 (short),1 (medium),2 (long)")


class SummarizeResponse(BaseModel):
    summary: CleanMarkdownStr = Field(..., description="Generated summary text")

class ChatRequest(BaseModel):
    message: str = Field(..., description="Message to send to the chat")
    
class ChatResponse(BaseModel):
    ai_response: CleanMarkdownStr = Field(..., description="Generated chat response")
    dispatched_tasks: Optional[List[DispatchedTaskResponse]] = Field(
        default=None,
        description="Background Temporal student study tasks dispatched during this turn.",
    )

class DeletePersonaResponse(BaseModel):
    user_id: str = Field(..., description="User ID whose persona was deleted")
    deleted: bool = Field(..., description="Indicates if the deletion was successful")
    message: str = Field(..., description="Status message")


class RunRAGEvalRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=200, description="Maximum unevaluated chat sessions to evaluate.")


class RunRAGEvalAcceptedResponse(BaseModel):
    status: str = Field(default="accepted", description="Async workflow dispatch status.")
    workflow_id: str = Field(..., description="Temporal workflow identifier.")


class RunRAGEvalStatusResponse(BaseModel):
    workflow_id: str = Field(..., description="Temporal workflow identifier.")
    status: str = Field(..., description="Current workflow execution status.")
    evaluated_count: int = Field(default=0, description="Number of sessions evaluated successfully.")
    failed_count: int = Field(default=0, description="Number of sessions that failed evaluation.")
    total_count: int = Field(default=0, description="Total unevaluated sessions fetched for this run.")
    error: Optional[str] = Field(default=None, description="Failure details if workflow failed.")