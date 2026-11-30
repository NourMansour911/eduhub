from langchain_core.runnables import Runnable
from temporalio import activity

from integrations.redis_provider import RedisProvider
from services.chatbot.post_processor import run_persona_and_summary_update
from temporal.constants import to_temporal_error

from .schemas import PersonaSummaryWorkflowInput


class ChatbotBGActivities:
    def __init__(
        self,
        redis_provider: RedisProvider,
        summary_chain: Runnable,
        persona_chain: Runnable,
    ) -> None:
        self.redis_provider = redis_provider
        self.summary_chain = summary_chain
        self.persona_chain = persona_chain

    @activity.defn
    async def update_persona_and_summary(self, input_dto: PersonaSummaryWorkflowInput) -> None:
        try:
            await run_persona_and_summary_update(
                redis_provider=self.redis_provider,
                summary_chain=self.summary_chain,
                persona_chain=self.persona_chain,
                student_id=input_dto.student_id,
                session_id=input_dto.session_id,
                user_query=input_dto.user_query,
                batch_history_str=input_dto.batch_history_str,
                current_persona=input_dto.current_persona,
                current_summary=input_dto.current_summary,
                run_persona=input_dto.run_persona,
                run_summary=input_dto.run_summary,
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc
