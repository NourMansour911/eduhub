from typing import Optional, List

from pydantic import BaseModel, Field


class RefGradingRequest(BaseModel):
    question_text: str = Field(..., description="The question text.")
    answer: str = Field(..., description="The reference answer provided by the doctor.")

class RefGradingResponse(BaseModel):
    question_id: str = Field(..., description="Stored answer identifier.")

class GradingRequest(BaseModel):
    question_id: str = Field(..., description="Stored answer identifier.")
    answer: str = Field(..., description="The student's answer to be graded.")


class GradingResponse(BaseModel):
    score: float = Field(..., ge=0, le=1, description="Final weighted score.")
    feedback: Optional[str] = Field(None, description="Optional feedback for the student.")
    student_answer: Optional[str] = Field(None, description="The student's answer that was graded.")
    question_id: Optional[str] = Field(None, description="The question identifier.")
    reference_answer: Optional[str] = Field(None, description="The reference answer used for grading.")


class BatchGradingRequest(BaseModel):
    items: List[GradingRequest] = Field(..., description="List of answers to grade.")
    threshold: float = Field(0.3, ge=0, le=1, description="Scores below this value are rounded down to zero.")


class BatchGradingResponse(BaseModel):
    results: List[GradingResponse] = Field(..., description="List of grading results.")


class BatchGradingAcceptedResponse(BaseModel):
    status: str = Field(default="accepted", description="Async batch grading dispatch status.")
    workflow_id: str = Field(..., description="Temporal workflow identifier for tracking grading progress.")
    total_items: int = Field(..., description="Total number of student answers submitted.")


class BatchGradingStatusResponse(BaseModel):
    workflow_id: str = Field(..., description="Temporal workflow identifier.")
    status: str = Field(..., description="Current grading workflow status.")
    graded_count: int = Field(default=0, description="Number of graded items completed so far.")
    total_items: int = Field(default=0, description="Total number of items in the batch.")
    error: Optional[str] = Field(default=None, description="Failure details if workflow failed.")


