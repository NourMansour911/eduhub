from datetime import timedelta

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
)

from helpers.logger import get_logger
from temporal.constants import RAG_EVAL_SCHEDULE_ID
from temporal.evaluation.schemas import RAGEvalWorkflowInput
from temporal.evaluation.workflow import RAGEvalWorkflow

logger = get_logger(__name__)


async def ensure_rag_eval_schedule(client: Client, task_queue: str) -> None:
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            RAGEvalWorkflow.run,
            RAGEvalWorkflowInput(limit=50),
            id="rag-eval-scheduled-run",
            task_queue=task_queue,
        ),
        spec=ScheduleSpec(
            intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))],
        ),
        policy=SchedulePolicy(
            overlap=ScheduleOverlapPolicy.SKIP,
        ),
    )
    try:
        await client.create_schedule(RAG_EVAL_SCHEDULE_ID, schedule)
        logger.info("Created Temporal Schedule '%s' (hourly on queue=%s).", RAG_EVAL_SCHEDULE_ID, task_queue)
    except ScheduleAlreadyRunningError:
        logger.info("Temporal Schedule '%s' already registered.", RAG_EVAL_SCHEDULE_ID)
