from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from enums import DBEnum
from models.student_artifact_model import StudentArtifactModel, WorkflowType


class StudentArtifactRepo:
    def __init__(self, db_client: Any):
        self.db_client = db_client
        self.collection_name = DBEnum.COLLECTION_STUDENT_ARTIFACT_NAME.value
        self.collection = self.db_client[self.collection_name]

    @classmethod
    async def create_instance(cls, db_client: Any) -> "StudentArtifactRepo":
        return cls(db_client)

    async def init_collection(self) -> None:
        existing = await self.db_client.list_collection_names()
        if self.collection_name not in existing:
            await self.db_client.create_collection(self.collection_name)
        for idx in self.get_indexes():
            await self.collection.create_index(
                idx["key"],
                name=idx.get("name"),
                unique=idx.get("unique", False),
            )

    @classmethod
    def get_indexes(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": [("workflow_id", 1)],
                "name": "workflow_id_unique_idx",
                "unique": True,
            },
            {
                "key": [("student_id", 1), ("created_at", -1)],
                "name": "student_created_at_idx",
                "unique": False,
            },
            {
                "key": [("student_id", 1), ("course_id", 1), ("task_type", 1)],
                "name": "student_course_type_idx",
                "unique": False,
            },
        ]

    async def create_artifact(self, doc: StudentArtifactModel) -> str:
        result = await self.collection.insert_one(
            doc.model_dump(by_alias=True, exclude_none=True)
        )
        doc.iid = str(result.inserted_id)
        return doc.iid

    async def mark_running(self, workflow_id: str) -> bool:
        now = datetime.now(timezone.utc)
        result = await self.collection.update_one(
            {"workflow_id": workflow_id},
            {"$set": {"status": "running", "updated_at": now}},
        )
        return result.modified_count > 0

    async def mark_completed(self, workflow_id: str, result_payload: Dict[str, Any]) -> bool:
        now = datetime.now(timezone.utc)
        result = await self.collection.update_one(
            {"workflow_id": workflow_id},
            {
                "$set": {
                    "status": "completed",
                    "result": result_payload,
                    "error_message": None,
                    "updated_at": now,
                    "completed_at": now,
                }
            },
        )
        return result.modified_count > 0

    async def mark_failed(self, workflow_id: str, error_message: str) -> bool:
        now = datetime.now(timezone.utc)
        result = await self.collection.update_one(
            {"workflow_id": workflow_id},
            {
                "$set": {
                    "status": "failed",
                    "error_message": error_message,
                    "updated_at": now,
                    "completed_at": now,
                }
            },
        )
        return result.modified_count > 0

    async def get_by_workflow_id(self, workflow_id: str) -> Optional[StudentArtifactModel]:
        record = await self.collection.find_one({"workflow_id": workflow_id})
        return StudentArtifactModel(**record) if record else None

    async def list_by_student(
        self,
        student_id: str,
        task_type: Optional[WorkflowType] = None,
        limit: int = 20,
    ) -> List[StudentArtifactModel]:
        query: Dict[str, Any] = {"student_id": student_id}
        if task_type is not None:
            query["task_type"] = task_type

        cursor = self.collection.find(query).sort("created_at", -1).limit(max(1, min(limit, 100)))
        items: List[StudentArtifactModel] = []
        async for doc in cursor:
            items.append(StudentArtifactModel(**doc))
        return items
