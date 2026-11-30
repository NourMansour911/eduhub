import json
from typing import Any, Dict, Optional

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from ..states import RAGSubgraphState, PlannerOutput
from .tools_registry import get_default_tools_registry
from helpers.logger import get_chatbot_logger
from services.chatbot.utils import format_step_output, format_nested_step_outputs, log_duration, deduplicate_tool_outputs, extract_llm_usage, extract_llm_metadata, build_llm_node_payload

logger = get_chatbot_logger(__name__)


class PlannerNode:
    SYSTEM_MSG = """
You are a DAG planner. Convert the user request to a tool plan DAG or clarification.

Rules:
1. Student ID is implicitly "$student_id" and Session ID is implicitly "$session_id"; never ask for them.
2. Match course names in the query to IDs in 'Enrolled Courses' (e.g., "Data Mining" -> course_id="IS422P"). Do not guess; clarify if ambiguous by setting status="clarification" and providing a clear question in 'clarification_question' asking the student which enrolled course they mean.
3. Pass data between steps using "$step_id.output_key" (matching the exact returns schema in Tools Registry, e.g. "$step_1.lectures[0].id").
4. Only assist with topics/courses in 'Enrolled Courses' and general university/platform/legal regulations. If user asks outside of these, output status="clarification" and provide a polite decline response in 'clarification_question'.
5. Simple greetings/chit-chat require no tools; output status="plan" with steps=[].
6. Adjust plan based on execution history/failures.
7. Only select dispatch_course_* async workflow tools for course-wide study plans, mock exams/quizzes, or weakness remediation packs. If required parameters (like course_id, days_available, num_questions, difficulty, or question_types) are missing or ambiguous, output status="clarification" instead of guessing.

Tools Registry:
{tools_registry}
"""

    CONTEXT_MSG = """
Enrolled Courses: {student_courses}

Execution History of the current message (use to adjust strategy & avoid repeated failures):
{past_attempts_tool_outputs}

{reflection_feedback}

Current User Query: {user_query}
"""

    def __init__(self, llm: ChatOpenAI, prompt: Optional[ChatPromptTemplate] = None):
        self.llm = llm
        base_prompt = prompt or ChatPromptTemplate.from_messages([
            ("system", self.SYSTEM_MSG),
            ("human", self.CONTEXT_MSG),
        ])
        self.prompt = base_prompt.partial(
            tools_registry=lambda: json.dumps(get_default_tools_registry(), ensure_ascii=True, indent=2)
        )

        raw_chain = self.prompt | llm.with_structured_output(PlannerOutput, method="function_calling", include_raw=True)
        self.chain = raw_chain

    async def __call__(self, state: RAGSubgraphState) -> Dict[str, Any]:
        past_attempts = list(state.past_attempts_tool_outputs)
        current_attempt = list(state.current_attempt_tool_outputs)
        

        if current_attempt:
            past_attempts = deduplicate_tool_outputs(past_attempts + current_attempt)
            current_attempt = []

        
        past_attempts_formatted = "\n\n".join([format_step_output(h, for_planning=True) for h in past_attempts]) if past_attempts else "No previous attempts."
        
        reflection_feedback = ""
        if state.reflection_decision and state.reflection_decision.decision == "replan":
            reflection_feedback = f"\n[CRITICAL FEEDBACK FROM PREVIOUS ATTEMPT]:\nThe previous plan failed or was insufficient. Reason: {state.reflection_decision.reason}\nYou MUST adjust your plan based on this feedback.\n"

        logger.info(
            "\n" + "="*80 + "\n"
            "[PLANNER NODE] STARTING EVALUATION\n"
            f"Session ID: {state.session_id}\n"
            f"Plan Attempt Number: {state.plan_attempts_count}\n"
            f"User Query: {state.user_query}\n"
            f"Enrolled Courses: {state.student_courses}\n"
            f"Past Attempts: {past_attempts_formatted}\n"
            f"Reflection Feedback: {reflection_feedback.strip() if reflection_feedback else 'None'}\n"
            + "="*80
        )

        async with log_duration(logger, f"Planner Node Chain Call (Attempt {state.plan_attempts_count})", session_id=state.session_id):
            raw_result = await self.chain.ainvoke({
                "user_query": state.user_query,
                "past_attempts_tool_outputs": past_attempts_formatted,
                "reflection_feedback": reflection_feedback,
                "student_courses": state.student_courses
            }, config={"run_name": f"Planner Chain Run (Attempt {state.plan_attempts_count})"})

        planner_output: PlannerOutput = raw_result["parsed"]
        usage = extract_llm_usage(raw_result.get("raw"))
        metadata = extract_llm_metadata(raw_result.get("raw"), self.llm)
        node_key = f"planner_{state.plan_attempts_count}"

        steps_logged = []
        if planner_output.steps:
            for step in planner_output.steps:
                steps_logged.append(f"  - ID: {step.id} | Tool: {step.tool_name} | Args: {step.args} | Depends: {step.depends_on}")
        steps_str = "\n".join(steps_logged) if steps_logged else "  (None)"

        logger.info(
            "\n" + "-"*80 + "\n"
            "[PLANNER NODE] DECISION GENERATED\n"
            f"Status: {planner_output.status.upper()}\n"
            f"Steps:\n{steps_str}\n"
            f"Clarification Question: {planner_output.clarification_question or 'None'}\n"
            f"Token Usage: {usage}\n"
            + "-"*80
        )

        updated_usage = dict(state.llm_usage_per_node)
        updated_usage[node_key] = build_llm_node_payload(usage, metadata)

        return {
            "planner_output": planner_output,
            "past_attempts_tool_outputs": past_attempts,
            "current_attempt_tool_outputs": current_attempt,
            "llm_usage_per_node": updated_usage,
        }
