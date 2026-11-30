from typing import Any, Dict, List, Optional

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from models.student_artifact_model import WeaknessRemediationResult, WeakTopicGap


class TopicRetrievalQuery(BaseModel):
    query: str
    lecture_id: Optional[str] = None
    course_id: Optional[str] = None


class GapDiagnosisOutput(BaseModel):
    identified_gaps: List[WeakTopicGap] = Field(default_factory=list)
    retrieval_queries: List[TopicRetrievalQuery] = Field(default_factory=list)


_GAP_DIAGNOSIS_SYSTEM = (
    "You are an academic diagnostic mentor identifying a student's weak concepts in a course.\n"
    "Rules:\n"
    "- Compare the student's past questions, archived session summaries, and persona against the course syllabus.\n"
    "- Identify concrete weak topics and output at most 5 specific VDB retrieval_queries (using lecture_id when known).\n"
    "- If the student has no prior history for this course, diagnose foundational syllabus checkpoints "
    "or emphasize the requested focus_area explicitly."
)

_GAP_DIAGNOSIS_HUMAN = (
    "Course: {course_name} (ID: {course_id})\n"
    "Focus Area Hint: {focus_area}\n"
    "Student Persona: {student_persona}\n\n"
    "Course Syllabus:\n{syllabus_summary}\n\n"
    "Recent Student Questions (Evaluation History):\n{recent_queries}\n\n"
    "Archived Session Summaries:\n{session_summaries}"
)

GAP_DIAGNOSIS_PROMPT = ChatPromptTemplate.from_messages([
    ("system", _GAP_DIAGNOSIS_SYSTEM),
    ("human", _GAP_DIAGNOSIS_HUMAN),
])

_REMEDIATION_GUIDE_SYSTEM = (
    "You are Nova, an educational mentor creating a grounded, focused revision and remediation guide.\n"
    "Rules:\n"
    "- Base every explanation, worked example, pitfall, and citation strictly on the retrieved lecture excerpts.\n"
    "- Keep technical terms and course names in their original form.\n"
    "- Never invent citations and never use emojis."
)

_REMEDIATION_GUIDE_HUMAN = (
    "Course: {course_name} (ID: {course_id})\n"
    "Student Persona: {student_persona}\n"
    "Diagnosis Basis Counts: {diagnosis_basis}\n\n"
    "Identified Gaps:\n{identified_gaps}\n\n"
    "Retrieved Lecture Excerpts:\n{retrieved_contexts}"
)

REMEDIATION_GUIDE_PROMPT = ChatPromptTemplate.from_messages([
    ("system", _REMEDIATION_GUIDE_SYSTEM),
    ("human", _REMEDIATION_GUIDE_HUMAN),
])


def build_gap_diagnosis_chain(
    llm: ChatOpenAI,
    prompt: Optional[ChatPromptTemplate] = None,
) -> Runnable:
    prompt_to_use = prompt or GAP_DIAGNOSIS_PROMPT

    def prepare_input(inputs: Dict[str, Any]) -> Dict[str, Any]:
        syllabus = inputs.get("syllabus_summary")
        if not syllabus:
            raise ValueError("syllabus_summary is required")
        return {
            "course_id": inputs.get("course_id", ""),
            "course_name": inputs.get("course_name", ""),
            "focus_area": inputs.get("focus_area") or "None provided",
            "student_persona": inputs.get("student_persona") or "No stored persona yet.",
            "syllabus_summary": syllabus,
            "recent_queries": inputs.get("recent_queries") or "None",
            "session_summaries": inputs.get("session_summaries") or "None",
        }

    return RunnableLambda(prepare_input) | prompt_to_use | llm.with_structured_output(
        GapDiagnosisOutput,
        method="function_calling",
    )


def build_remediation_synthesis_chain(
    llm: ChatOpenAI,
    prompt: Optional[ChatPromptTemplate] = None,
) -> Runnable:
    prompt_to_use = prompt or REMEDIATION_GUIDE_PROMPT

    def prepare_input(inputs: Dict[str, Any]) -> Dict[str, Any]:
        gaps = inputs.get("identified_gaps")
        if not gaps:
            raise ValueError("identified_gaps is required")
        return {
            "course_id": inputs.get("course_id", ""),
            "course_name": inputs.get("course_name", ""),
            "student_persona": inputs.get("student_persona") or "General friendly student.",
            "diagnosis_basis": inputs.get("diagnosis_basis") or {},
            "identified_gaps": gaps,
            "retrieved_contexts": inputs.get("retrieved_contexts") or "No excerpts retrieved.",
        }

    return RunnableLambda(prepare_input) | prompt_to_use | llm.with_structured_output(
        WeaknessRemediationResult,
        method="function_calling",
    )
