from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from models.student_artifact_model import ArtifactStatus, StudentArtifactModel, WorkflowType


class StudyPlanTaskRequest(BaseModel):
    student_id: str = Field(..., min_length=1, description="Student identifier")
    course_id: str = Field(..., min_length=1, description="Enrolled course identifier")
    goal: str = Field(..., min_length=3, max_length=300, description="Target learning/exam goal")
    days_available: int = Field(..., ge=1, le=90, description="Number of days available")
    hours_per_day: Optional[float] = Field(default=None, ge=0.5, le=12.0, description="Daily study budget")
    session_id: Optional[str] = Field(default=None, description="Active chat session ID if available")


class CourseQuizTaskRequest(BaseModel):
    student_id: str = Field(..., min_length=1, description="Student identifier")
    course_id: str = Field(..., min_length=1, description="Enrolled course identifier")
    lecture_ids: Optional[List[str]] = Field(default=None, min_length=1, description="Optional lecture filter")
    num_questions: int = Field(..., ge=3, le=40, description="Total number of questions to generate")
    difficulty: Literal["easy", "medium", "hard", "mixed"] = Field(..., description="Target quiz difficulty")
    question_types: List[Literal["mcq", "essay"]] = Field(min_length=1, description="Allowed question formats")
    focus_topics: Optional[str] = Field(default=None, max_length=300, description="Optional focus topics")
    session_id: Optional[str] = Field(default=None, description="Active chat session ID if available")


class WeaknessRemediationTaskRequest(BaseModel):
    student_id: str = Field(..., min_length=1, description="Student identifier")
    course_id: str = Field(..., min_length=1, description="Enrolled course identifier")
    focus_area: Optional[str] = Field(default=None, max_length=300, description="Optional weak area hint")
    session_id: Optional[str] = Field(default=None, description="Active chat session ID if available")


class DispatchedTaskResponse(BaseModel):
    workflow_id: str
    task_type: WorkflowType
    status: str
    course_id: str
    message: str


class TaskStatusResponse(BaseModel):
    workflow_id: str
    task_type: WorkflowType
    status: ArtifactStatus
    progress: Optional[Dict[str, Any]] = None
    result: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None


class StudentTaskListResponse(BaseModel):
    items: List[StudentArtifactModel] = Field(default_factory=list)
