from typing import List, Optional

from pydantic import BaseModel, Field

from schemas import GradingRequest


class BatchGradingWorkflowInput(BaseModel):
    items: List[GradingRequest]
    threshold: float = 0.3


class BatchGradingProgressDTO(BaseModel):
    status: str
    graded_count: int = 0
    total_items: int = 0
    error: Optional[str] = Field(default=None)
