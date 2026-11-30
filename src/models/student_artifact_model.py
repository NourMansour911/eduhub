from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from models.mongo_document_model import MongoDocumentModel

WorkflowType = Literal["study_plan", "course_quiz", "weakness_remediation"]
ArtifactStatus = Literal["queued", "running", "completed", "failed"]


class LectureStudyBlock(BaseModel):
    lecture_id: str
    lecture_name: str
    focus_topics: List[str] = Field(default_factory=list)
    key_takeaways: List[str] = Field(default_factory=list)
    recommended_actions: List[str] = Field(default_factory=list)
    checkpoint_question: str


class StudyDayItem(BaseModel):
    day_number: int = Field(..., ge=1)
    title: str
    estimated_hours: float = Field(..., ge=0.25)
    lectures: List[LectureStudyBlock] = Field(default_factory=list)


class StudyPlanResult(BaseModel):
    course_id: str
    course_name: str
    goal: str
    total_days: int = Field(..., ge=1)
    strategy_notes: str
    days: List[StudyDayItem] = Field(default_factory=list)
    missing_lectures: List[str] = Field(default_factory=list)


class MCQQuestionItem(BaseModel):
    question_id: str
    lecture_id: str
    lecture_name: str
    difficulty: str
    question: str
    options: List[str] = Field(..., min_length=2)
    correct_option_index: int = Field(..., ge=0)
    explanation: str
    citation: str


class EssayQuestionItem(BaseModel):
    question_id: str
    lecture_id: str
    lecture_name: str
    difficulty: str
    question: str
    model_answer: str
    grading_rubric: List[str] = Field(default_factory=list)
    citation: str


class CourseQuizResult(BaseModel):
    course_id: str
    course_name: str
    difficulty: str
    total_questions: int = Field(..., ge=1)
    covered_lectures: List[Dict[str, str]] = Field(default_factory=list)
    mcq_questions: List[MCQQuestionItem] = Field(default_factory=list)
    essay_questions: List[EssayQuestionItem] = Field(default_factory=list)


class WeakTopicGap(BaseModel):
    topic: str
    evidence_from_history: str
    related_lecture_id: str = ""
    related_lecture_name: str = ""
    severity: Literal["high", "medium", "low"] = "medium"


class RemediationSection(BaseModel):
    topic: str
    clear_explanation: str
    worked_example: str
    common_pitfalls: List[str] = Field(default_factory=list)
    practice_prompts: List[str] = Field(default_factory=list)
    citations: List[str] = Field(default_factory=list)


class WeaknessRemediationResult(BaseModel):
    course_id: str
    course_name: str
    diagnosis_basis: Dict[str, int] = Field(default_factory=dict)
    identified_gaps: List[WeakTopicGap] = Field(default_factory=list)
    remediation_sections: List[RemediationSection] = Field(default_factory=list)
    next_steps: List[str] = Field(default_factory=list)


class StudentArtifactModel(MongoDocumentModel):
    workflow_id: str = Field(..., description="Temporal workflow execution identifier")
    student_id: str = Field(..., description="Student identifier")
    course_id: str = Field(..., description="Course identifier")
    course_name: str = Field(default="", description="Course display name")
    task_type: WorkflowType = Field(..., description="Student async workflow type")
    status: ArtifactStatus = Field(default="queued", description="Lifecycle state")
    request_params: Dict[str, Any] = Field(default_factory=dict)
    result: Optional[Dict[str, Any]] = Field(default=None)
    error_message: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: Optional[datetime] = Field(default=None)
