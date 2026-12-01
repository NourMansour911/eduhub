from datetime import timedelta
from typing import List, Optional

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from temporal.constants import FAST_DB_RETRY, LLM_RETRY
    from .activities import EvalActivities
    from .schemas import RAGEvalProgressDTO, RAGEvalWorkflowInput, RAGEvalWorkflowResult


@workflow.defn
class RAGEvalWorkflow:
    def __init__(self) -> None:
        self._status: str = "initialized"
        self._evaluated_count: int = 0
        self._failed_count: int = 0
        self._total_count: int = 0
        self._error: Optional[str] = None

    @workflow.query
    def get_progress(self) -> RAGEvalProgressDTO:
        return RAGEvalProgressDTO(
            status=self._status,
            evaluated_count=self._evaluated_count,
            failed_count=self._failed_count,
            total_count=self._total_count,
            error=self._error,
        )

    @workflow.run
    async def run(self, input_dto: RAGEvalWorkflowInput) -> RAGEvalWorkflowResult:
        self._status = "fetching_unevaluated"
        try:
            eval_ids: List[str] = await workflow.execute_activity_method(
                EvalActivities.fetch_unevaluated_eval_ids,
                input_dto.limit,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )
            self._total_count = len(eval_ids)
            if not eval_ids:
                self._status = "completed"
                return RAGEvalWorkflowResult(evaluated_count=0, failed_count=0, total_count=0)

            self._status = "evaluating"
            workflow.logger.info(f"Evaluating {self._total_count} RAG sessions")
            for eval_id in eval_ids:
                try:
                    did_eval = await workflow.execute_activity_method(
                        EvalActivities.evaluate_single_rag_session,
                        eval_id,
                        start_to_close_timeout=timedelta(minutes=2),
                        retry_policy=LLM_RETRY,
                    )
                    if did_eval:
                        self._evaluated_count += 1
                except Exception as exc:
                    self._failed_count += 1
                    workflow.logger.warning(f"Failed evaluating RAG session '{eval_id}': {exc}")

            self._status = "completed"
            return RAGEvalWorkflowResult(
                evaluated_count=self._evaluated_count,
                failed_count=self._failed_count,
                total_count=self._total_count,
            )
        except Exception as exc:
            self._status = "failed"
            self._error = str(exc)
            raise
