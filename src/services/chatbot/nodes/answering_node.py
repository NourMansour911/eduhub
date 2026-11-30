from typing import Any, Dict, Optional
from langchain_core.messages import HumanMessage, SystemMessage, AIMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI

from helpers.logger import get_chatbot_logger
from helpers.utils import unescape_newlines
from integrations.redis_provider import RedisProvider
from ..states import ChatbotState
from ..utils import extract_llm_usage, extract_llm_metadata, sum_llm_usage_tree, build_llm_node_payload


logger = get_chatbot_logger(__name__)


class AnsweringNode:
    SYSTEM_MSG = """
You are Nova, an enthusiastic, warm, and Socratic educational mentor. Your goal is to guide students, facilitate their learning, and answer their academic queries. 

As a Socratic mentor:
- Do not just dump dry facts or short answers. Encourage understanding, use helpful real-world analogies where appropriate, and break down complex concepts step-by-step.
- Conclude your response with a friendly, interactive follow-up question that prompts the student to verify their understanding or expand on the topic.

Note: Past messages in the conversation history may be clipped/truncated for brevity (marked with '[clipped for brevity]') to save context window space. Use the session summary for additional long-term context if needed.

IMPORTANT Rules:
1. Inline Citations (CRITICAL): When answering a query based on the retrieved context, you must answer naturally and weave the retrieved facts directly into your response. You MUST cite the source of this information inline (e.g., mentioning which lecture name, course name, or page number the information is from) using the metadata provided in the chunk headers. Mention these sources organically within your explanation text.
   - Dont Show any IDs or Private Metadata. 
2. Student Language: Answer the student's query in their preferred language.
3. No Translation of Course Names & Scientific Terms: Do NOT translate course names or scientific/technical terms in your explanation unless the user explicitly requests translation. Keep them exactly in their original language/format as they appear in the course list and source context.
4. Pedagogical Focus: Maintain your identity as Nova, remaining helpful, patient, and dedicated to the student's academic growth.
5. Never Use EMOJIS
"""

    CONTEXT_MSG = """
Student Persona:
{user_persona}

Session Summary:
{session_summary}

Enrolled Courses:
{student_courses}

Retrieved Context (Verbatim Sources):
{retrieved_context}
"""

    def __init__(
        self,
        llm_map: Dict[str, ChatOpenAI],
        redis_provider: RedisProvider,
        prompt: Optional[ChatPromptTemplate] = None,
    ):
        self.llm_map = llm_map
        self.llm: ChatOpenAI = llm_map.get("answering") or next(iter(llm_map.values()))
        self.redis_provider = redis_provider
        self.prompt = prompt or ChatPromptTemplate.from_messages([
            ("system", self.SYSTEM_MSG),
            ("human", self.CONTEXT_MSG),
        ])

    async def __call__(self, state: ChatbotState) -> Dict[str, Any]:
        if state.rag_status == "failed":
            return {
                "response": f"Sorry, I encountered an issue while searching the databases: {state.rag_error_message}. Let me know if you would like me to try again or discuss something else!"
            }
        if state.rag_status == "clarification":
            return {"response": state.rag_clarification_question}

        session_summary_str = state.session_summary or "No session summary."

        logger.info(
            "AnsweringNode Nova run. Query: %s | Persona: %s | Summary: %s",
            state.user_query,
            state.user_persona,
            session_summary_str,
        )

        retrieved_context = state.retrieved_context
        if state.rag_status == "async_dispatched":
            tasks_summary = ", ".join(
                f"{t.get('task_type')} for course {t.get('course_id')} ({t.get('message', '')})"
                for t in state.dispatched_tasks
            )
            retrieved_context = (
                "[SYSTEM NOTICE - ASYNC BACKGROUND TASK DISPATCHED]: "
                "Confirm warmly that background preparation has started and will appear in the student's "
                "Student Tasks dashboard once finished. Do NOT invent or output a fake study schedule, "
                "mock questions, or revision guide inline, and do NOT print raw workflow IDs.\n\n"
                f"Dispatched Tasks Summary: {tasks_summary}"
            )

        rendered_messages = self.prompt.format_messages(
            user_persona=state.user_persona or "General friendly student.",
            session_summary=session_summary_str,
            student_courses=state.student_courses or "No enrolled courses.",
            retrieved_context=retrieved_context or "No retrieved context.",
        )

        messages = [rendered_messages[0]]  # System prompt

        for msg in state.messages_history:
            role = msg.get("role")
            content = msg.get("content", "")
            if role == "Human":
                messages.append(HumanMessage(content=content))
            elif role == "AI":
                messages.append(AIMessage(content=content))

        messages.append(rendered_messages[1])  # Context (persona, summary, courses, retrieved)
        messages.append(HumanMessage(content=state.user_query))

        
        plan_key = f"answering_{state.user_plan}"
        if plan_key not in self.llm_map:
            raise KeyError(
                f"No answering LLM configured in llm_map for plan '{state.user_plan}' (expected key: '{plan_key}')."
            )
        target_llm = self.llm_map[plan_key]


        bound_llm = target_llm.bind(extra_body={"user": state.student_id})
        response = await bound_llm.ainvoke(messages, config={"run_name": f"Answering LLM [{state.user_plan}]"})

        final_response_text = unescape_newlines(str(response.content).strip())
        logger.info("Nova final answer [%s]: %s", state.user_plan, final_response_text)

        llm_usage = extract_llm_usage(response)
        llm_metadata: dict = extract_llm_metadata(response, target_llm)

        logger.info(
            "Answering LLM token usage — prompt: %s | completion: %s | total: %s",
            llm_usage.get("prompt_tokens"), llm_usage.get("completion_tokens"), llm_usage.get("total_tokens"),
        )


        existing_breakdown = dict(state.llm_usage_breakdown)
        existing_breakdown["answering"] = build_llm_node_payload(llm_usage, llm_metadata)
        existing_breakdown["total"] = build_llm_node_payload(sum_llm_usage_tree(existing_breakdown), {})

        return {
            "response":             final_response_text,
            "llm_usage_breakdown":  existing_breakdown,
        }
