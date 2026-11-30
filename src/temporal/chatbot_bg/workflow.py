from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from temporal.constants import LLM_RETRY
    from .activities import ChatbotBGActivities
    from .schemas import PersonaSummaryWorkflowInput


@workflow.defn
class PersonaSummaryUpdateWorkflow:
    @workflow.run
    async def run(self, input_dto: PersonaSummaryWorkflowInput) -> None:
        await workflow.execute_activity_method(
            ChatbotBGActivities.update_persona_and_summary,
            input_dto,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=LLM_RETRY,
        )
