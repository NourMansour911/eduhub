from typing import Any, Dict, List, Optional

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from models.student_artifact_model import CourseQuizResult, EssayQuestionItem, MCQQuestionItem


class LectureQuizChunkOutput(BaseModel):
    mcq_questions: List[MCQQuestionItem] = Field(default_factory=list)
    essay_questions: List[EssayQuestionItem] = Field(default_factory=list)


_QUIZ_MAP_SYSTEM = (
    "You are an academic exam author writing rigorous mock quiz questions grounded strictly in a university lecture.\n"
    "Rules:\n"
    "- Generate the requested count split cleanly across allowed question_types ('mcq', 'essay') at the target difficulty.\n"
    "- Every MCQ must provide 4 distinct options, a valid 0-based correct_option_index, a concise explanation, and citation.\n"
    "- Every Essay question must include a model_answer, grading_rubric items, and citation.\n"
    "- Use exact lecture_id and lecture_name provided."
)

_QUIZ_MAP_HUMAN = (
    "Lecture ID: {lecture_id}\n"
    "Lecture Name: {lecture_name}\n"
    "Question Quota: {question_quota}\n"
    "Difficulty: {difficulty}\n"
    "Allowed Question Types: {question_types}\n"
    "Focus Topics: {focus_topics}\n\n"
    "Lecture Content & Summary:\n{lecture_material}\n\n"
    "Topic Excerpts (if searched):\n{topic_excerpts}"
)

QUIZ_MAP_PROMPT = ChatPromptTemplate.from_messages([
    ("system", _QUIZ_MAP_SYSTEM),
    ("human", _QUIZ_MAP_HUMAN),
])

_QUIZ_REDUCE_SYSTEM = (
    "You are an exam editor curating final mock quiz items across course lectures.\n"
    "Rules:\n"
    "- Remove duplicate or nearly identical questions.\n"
    "- Verify valid MCQ option counts and correct_option_index bounds.\n"
    "- Ensure total_questions == len(mcq_questions) + len(essay_questions), targeting num_questions closely.\n"
    "- Only include question types present in allowed question_types."
)

_QUIZ_REDUCE_HUMAN = (
    "Course: {course_name} (ID: {course_id})\n"
    "Target Total Questions: {num_questions}\n"
    "Difficulty: {difficulty}\n"
    "Allowed Question Types: {question_types}\n"
    "Covered Lectures: {covered_lectures}\n\n"
    "Candidate Questions:\n{candidate_items}"
)

QUIZ_REDUCE_PROMPT = ChatPromptTemplate.from_messages([
    ("system", _QUIZ_REDUCE_SYSTEM),
    ("human", _QUIZ_REDUCE_HUMAN),
])


def build_lecture_quiz_chain(
    llm: ChatOpenAI,
    prompt: Optional[ChatPromptTemplate] = None,
) -> Runnable:
    prompt_to_use = prompt or QUIZ_MAP_PROMPT

    def prepare_input(inputs: Dict[str, Any]) -> Dict[str, Any]:
        material = (inputs.get("lecture_material") or "").strip()
        if not material:
            raise ValueError("lecture_material is required")
        return {
            "lecture_id": inputs.get("lecture_id", ""),
            "lecture_name": inputs.get("lecture_name", ""),
            "question_quota": int(inputs.get("question_quota") or 1),
            "difficulty": inputs.get("difficulty", "medium"),
            "question_types": ", ".join(inputs.get("question_types") or ["mcq"]),
            "focus_topics": inputs.get("focus_topics") or "General core topics",
            "lecture_material": material,
            "topic_excerpts": inputs.get("topic_excerpts") or "None",
        }

    return RunnableLambda(prepare_input) | prompt_to_use | llm.with_structured_output(
        LectureQuizChunkOutput,
        method="function_calling",
    )


def build_quiz_curation_chain(
    llm: ChatOpenAI,
    prompt: Optional[ChatPromptTemplate] = None,
) -> Runnable:
    prompt_to_use = prompt or QUIZ_REDUCE_PROMPT

    def prepare_input(inputs: Dict[str, Any]) -> Dict[str, Any]:
        candidates = inputs.get("candidate_items")
        if not candidates:
            raise ValueError("candidate_items is required")
        return {
            "course_id": inputs.get("course_id", ""),
            "course_name": inputs.get("course_name", ""),
            "num_questions": int(inputs.get("num_questions") or 1),
            "difficulty": inputs.get("difficulty", "medium"),
            "question_types": ", ".join(inputs.get("question_types") or ["mcq"]),
            "covered_lectures": inputs.get("covered_lectures", []),
            "candidate_items": candidates,
        }

    return RunnableLambda(prepare_input) | prompt_to_use | llm.with_structured_output(
        CourseQuizResult,
        method="function_calling",
    )
