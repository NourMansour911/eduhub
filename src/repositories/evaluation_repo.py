from typing import Any, Dict, List, Optional

from enums.db_enum import DBEnum
from models.evaluation_model import EvaluationMetricsLayer, EvaluationModel


class EvaluationRepo:
    def __init__(self, db_client: Any):
        self.db_client = db_client
        self.collection_name = DBEnum.COLLECTION_EVAL_SESSION_NAME.value
        self.collection = self.db_client[self.collection_name]

    @classmethod
    async def create_instance(cls, db_client: Any) -> "EvaluationRepo":
        return cls(db_client)

    @classmethod
    def get_indexes(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": [("request.student_id", 1), ("created_at", -1)],
                "name": "eval_student_created_idx",
                "unique": False,
            },
            {
                "key": [("evaluation.is_evaluated", 1)],
                "name": "eval_is_evaluated_idx",
                "unique": False,
            },
            {
                "key": [("evaluation.is_evaluated", 1), ("created_at", 1)],
                "name": "eval_pending_created_idx",
                "unique": False,
            },
        ]

    async def init_collection(self) -> None:
        existing_collections = await self.db_client.list_collection_names()
        if self.collection_name not in existing_collections:
            await self.db_client.create_collection(self.collection_name)
        for idx in self.get_indexes():
            await self.collection.create_index(
                idx["key"],
                name=idx.get("name"),
                unique=idx.get("unique", False),
            )

    async def add_eval_session(self, doc: EvaluationModel) -> str:
        result = await self.collection.insert_one(
            doc.model_dump(by_alias=True, exclude_none=True)
        )
        doc.iid = str(result.inserted_id)
        return doc.iid

    async def update_evaluation_results(self, session_id: str, eval_data: EvaluationMetricsLayer) -> bool:
        from bson import ObjectId

        result = await self.collection.update_one(
            {"_id": ObjectId(session_id)},
            {"$set": {"evaluation": eval_data.model_dump(exclude_none=True)}},
        )
        return result.modified_count > 0

    async def get_eval_session_by_id(self, session_id: str) -> Optional[EvaluationModel]:
        from bson import ObjectId

        if not ObjectId.is_valid(session_id):
            return None
        doc = await self.collection.find_one({"_id": ObjectId(session_id)})
        return EvaluationModel.model_validate(doc) if doc else None

    async def get_unevaluated_sessions(self, limit: int = 100) -> List[EvaluationModel]:
        cursor = (
            self.collection
            .find({"evaluation.is_evaluated": False})
            .sort("created_at", 1)
            .limit(max(1, limit))
        )
        sessions: List[EvaluationModel] = []
        async for doc in cursor:
            sessions.append(EvaluationModel.model_validate(doc))
        return sessions

    async def get_recent_student_sessions(
        self,
        student_id: str,
        limit: int = 30,
        include_guardrail_turns: bool = False,
    ) -> List[EvaluationModel]:
        query: Dict[str, Any] = {"request.student_id": student_id}
        if not include_guardrail_turns:
            # Exclude blocked/greeting guardrail interceptions from academic history lookups
            query["turn_type"] = {"$nin": ["guardrail_blocked", "guardrail_greeting"]}
            query["request.context_data.guardrail_action"] = {"$exists": False}

        cursor = (
            self.collection
            .find(query)
            .sort("created_at", -1)
            .limit(max(1, limit))
        )
        sessions: List[EvaluationModel] = []
        async for doc in cursor:
            sessions.append(EvaluationModel.model_validate(doc))
        return sessions
