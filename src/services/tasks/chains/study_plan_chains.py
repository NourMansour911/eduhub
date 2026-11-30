from typing import Any, Dict, List, Literal, Optional

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from models.student_artifact_model import StudyPlanResult


class LectureStudySummary(BaseModel):
    lecture_id: str
    lecture_name: str
    core_concepts: List[str] = Field(default_factory=list)
    difficulty_level: Literal["beginner", "intermediate", "advanced"] = "intermediate"
    estimated_study_hours: float = Field(default=1.5, ge=0.25)
    prerequisite_topics: List[str] = Field(default_factory=list)
    key_formulas_or_definitions: List[str] = Field(default_factory=list)


_STUDY_PLAN_MAP_SYSTEM = (
    "You are an academic curriculum analyst condensing a single university lecture "
    "into a compact structured study specification.\n"
    "Focus strictly on facts present in the lecture material, key concepts, prerequisite concepts, "
    "critical formulas or definitions, difficulty, and realistic study time."
)

_STUDY_PLAN_MAP_HUMAN = (
    "Course: {course_name}\n"
    "Student Goal: {goal}\n"
    "Lecture ID: {lecture_id}\n"
    "Lecture Name: {lecture_name}\n\n"
    "Lecture Material:\n{lecture_content}"
)

STUDY_PLAN_MAP_PROMPT = ChatPromptTemplate.from_messages([
    ("system", _STUDY_PLAN_MAP_SYSTEM),
    ("human", _STUDY_PLAN_MAP_HUMAN),
])

_STUDY_PLAN_REDUCE_SYSTEM = (
    "You are Nova, an expert educational mentor designing a personalized, day-by-day course study plan.\n"
    "Rules:\n"
    "- Distribute ALL condensed lectures logically across the exact number of available days, respecting prerequisites.\n"
    "- Adapt pacing, study notes, and recommended exercises to the Student Persona if provided.\n"
    "- Keep technical terms and lecture names accurate (never invent lectures or IDs).\n"
    "- Include every un-ingested syllabus item transparently in missing_lectures.\n"
    "- Never use emojis."
)

_STUDY_PLAN_REDUCE_HUMAN = (
    "Course: {course_name} (ID: {course_id})\n"
    "Goal: {goal}\n"
    "Total Days Available: {days_available}\n"
    "Hours Per Day Target: {hours_per_day}\n"
    "Student Persona: {student_persona}\n"
    "Missing (Not Yet Ingested) Lectures: {missing_lectures}\n\n"
    "Condensed Lectures:\n{condensed_lectures}"
)

STUDY_PLAN_REDUCE_PROMPT = ChatPromptTemplate.from_messages([
    ("system", _STUDY_PLAN_REDUCE_SYSTEM),
    ("human", _STUDY_PLAN_REDUCE_HUMAN),
])


def build_lecture_condensation_chain(
    llm: ChatOpenAI,
    prompt: Optional[ChatPromptTemplate] = None,
) -> Runnable:
    prompt_to_use = prompt or STUDY_PLAN_MAP_PROMPT

    def prepare_input(inputs: Dict[str, Any]) -> Dict[str, Any]:
        content = (inputs.get("lecture_content") or "").strip()
        if not content:
            raise ValueError("lecture_content is required")
        return {
            "course_name": inputs.get("course_name", ""),
            "goal": inputs.get("goal", "Master the course material"),
            "lecture_id": inputs.get("lecture_id", ""),
            "lecture_name": inputs.get("lecture_name", ""),
            "lecture_content": content,
        }

    return RunnableLambda(prepare_input) | prompt_to_use | llm.with_structured_output(
        LectureStudySummary,
        method="function_calling",
    )


def build_study_plan_synthesis_chain(
    llm: ChatOpenAI,
    prompt: Optional[ChatPromptTemplate] = None,
) -> Runnable:
    prompt_to_use = prompt or STUDY_PLAN_REDUCE_PROMPT

    def prepare_input(inputs: Dict[str, Any]) -> Dict[str, Any]:
        condensed = inputs.get("condensed_lectures")
        if not condensed:
            raise ValueError("condensed_lectures is required")
        return {
            "course_id": inputs.get("course_id", ""),
            "course_name": inputs.get("course_name", ""),
            "goal": inputs.get("goal", ""),
            "days_available": int(inputs.get("days_available") or 1),
            "hours_per_day": inputs.get("hours_per_day") or "Flexible",
            "student_persona": inputs.get("student_persona") or "No stored persona yet.",
            "missing_lectures": inputs.get("missing_lectures") or "None",
            "condensed_lectures": condensed,
        }

    return RunnableLambda(prepare_input) | prompt_to_use | llm.with_structured_output(
        StudyPlanResult,
        method="function_calling",
    )
