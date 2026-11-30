from typing import Optional

from pydantic import BaseModel, Field


class RAGEvalJudgeOutput(BaseModel):
    faithfulness: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Whether the final answer is strictly grounded in retrieved context without hallucinations.",
    )
    answer_relevancy: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="How completely and directly the final answer addresses the user query.",
    )
    context_precision: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="How relevant and signal-rich the retrieved context is for answering the query.",
    )
    reason: str = Field(..., description="Concise explanation of the scores.")


class RAGEvalWorkflowInput(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)


class RAGEvalProgressDTO(BaseModel):
    status: str
    evaluated_count: int = 0
    failed_count: int = 0
    total_count: int = 0
    error: Optional[str] = None


class RAGEvalWorkflowResult(BaseModel):
    evaluated_count: int
    failed_count: int
    total_count: int
