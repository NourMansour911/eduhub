from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class LectureRefDTO(BaseModel):
    lecture_id: str
    lecture_name: str
    order: int = 0


class SyllabusSnapshotDTO(BaseModel):
    course_id: str
    course_name: str
    available_lectures: List[LectureRefDTO] = Field(default_factory=list)
    missing_lecture_titles: List[str] = Field(default_factory=list)


class StudentHistorySnapshotDTO(BaseModel):
    persona: Optional[str] = None
    recent_queries: List[Dict[str, Any]] = Field(default_factory=list)
    session_summaries: List[str] = Field(default_factory=list)


class StudyPlanWorkflowInput(BaseModel):
    workflow_id: str
    student_id: str
    course_id: str
    course_name: str
    goal: str
    days_available: int
    hours_per_day: Optional[float] = None
    session_id: Optional[str] = None
    user_plan: str = "free"


class CourseQuizWorkflowInput(BaseModel):
    workflow_id: str
    student_id: str
    course_id: str
    course_name: str
    lecture_ids: Optional[List[str]] = None
    num_questions: int
    difficulty: Literal["easy", "medium", "hard", "mixed"]
    question_types: List[Literal["mcq", "essay"]]
    focus_topics: Optional[str] = None
    session_id: Optional[str] = None
    user_plan: str = "free"


class WeaknessRemediationWorkflowInput(BaseModel):
    workflow_id: str
    student_id: str
    course_id: str
    course_name: str
    focus_area: Optional[str] = None
    session_id: Optional[str] = None
    user_plan: str = "free"


class WorkflowProgressDTO(BaseModel):
    stage: str
    completed_steps: int = 0
    total_steps: int = 0
    message: str = ""


class WorkflowArtifactOutputDTO(BaseModel):
    workflow_id: str
    artifact_id: str
    status: str
