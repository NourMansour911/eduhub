from typing import Dict, List

from temporalio import activity

from schemas import GradingRequest, GradingResponse
from services.grading.set_score import SetScoreService
from temporal.constants import to_temporal_error


class GradingActivities:
    def __init__(self, set_score_service: SetScoreService) -> None:
        self.set_score_service = set_score_service

    @activity.defn
    async def load_grading_references(self, question_ids: List[str]) -> Dict[str, Dict[str, str]]:
        try:
            return await self.set_score_service.fetch_references(question_ids)
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def grade_sub_batch(
        self,
        items: List[GradingRequest],
        references: Dict[str, Dict[str, str]],
        threshold: float,
    ) -> List[GradingResponse]:
        try:
            results = await self.set_score_service.grade_items(
                items=items,
                references=references,
                threshold=threshold,
            )
            activity.heartbeat(f"graded {len(results)} items")
            return results
        except Exception as exc:
            raise to_temporal_error(exc) from exc
