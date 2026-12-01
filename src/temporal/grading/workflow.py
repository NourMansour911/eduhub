from datetime import timedelta
from typing import Dict, List, Optional

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from schemas import BatchGradingResponse, GradingResponse
    from temporal.constants import FAST_DB_RETRY, HEAVY_LLM_RETRY
    from .activities import GradingActivities
    from .schemas import BatchGradingProgressDTO, BatchGradingWorkflowInput

_GRADING_SUB_BATCH_SIZE = 5


@workflow.defn
class BatchGradingWorkflow:
    def __init__(self) -> None:
        self._status: str = "initialized"
        self._graded_count: int = 0
        self._total_items: int = 0
        self._error: Optional[str] = None

    @workflow.query
    def get_progress(self) -> BatchGradingProgressDTO:
        return BatchGradingProgressDTO(
            status=self._status,
            graded_count=self._graded_count,
            total_items=self._total_items,
            error=self._error,
        )

    @workflow.run
    async def run(self, input_dto: BatchGradingWorkflowInput) -> BatchGradingResponse:
        self._total_items = len(input_dto.items)
        self._status = "loading_references"

        if not input_dto.items:
            self._status = "completed"
            return BatchGradingResponse(results=[])

        try:
            question_ids = [item.question_id for item in input_dto.items]
            references: Dict[str, Dict[str, str]] = await workflow.execute_activity_method(
                GradingActivities.load_grading_references,
                question_ids,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )

            self._status = "grading"
            workflow.logger.info(f"BatchGradingWorkflow grading {self._total_items} items")
            all_results: List[GradingResponse] = []

            for start in range(0, len(input_dto.items), _GRADING_SUB_BATCH_SIZE):
                chunk = input_dto.items[start : start + _GRADING_SUB_BATCH_SIZE]
                sub_results: List[GradingResponse] = await workflow.execute_activity_method(
                    GradingActivities.grade_sub_batch,
                    args=[chunk, references, input_dto.threshold],
                    start_to_close_timeout=timedelta(minutes=3),
                    heartbeat_timeout=timedelta(seconds=45),
                    retry_policy=HEAVY_LLM_RETRY,
                )
                all_results.extend(sub_results)
                self._graded_count = len(all_results)

            self._status = "completed"
            return BatchGradingResponse(results=all_results)
        except Exception as exc:
            self._status = "failed"
            self._error = str(exc)
            raise
