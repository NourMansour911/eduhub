from typing import Any, Dict, List

from bson import ObjectId
from pymongo import UpdateOne

from enums import DBEnum
from models import LectureModel


class LectureRepo:

    def __init__(self, db_client: object):
        self.db_client = db_client
        self.collection_name = DBEnum.COLLECTION_LECTURE_NAME.value
        self.collection = self.db_client[self.collection_name]

    @classmethod
    async def create_instance(cls, db_client: object):
        return cls(db_client)

    async def init_collection(self):
        existing_collections = await self.db_client.list_collection_names()
        if self.collection_name not in existing_collections:
            await self.db_client.create_collection(self.collection_name)

            for idx in self.get_indexes():
                await self.collection.create_index(
                    idx["key"],
                    name=idx.get("name"),
                    unique=idx.get("unique", False),
                )

    @classmethod
    def get_indexes(cls):
        return [
            {
                "key": [("course_id", 1)],
                "name": "course_id_index_1",
                "unique": False,
            },
            {
                "key": [("lecture_id", 1)],
                "name": "lecture_id_index_1",
                "unique": True,
            },
        ]

    @staticmethod
    def _normalize_lecture_id(lecture_id: str) -> str:
        return str(lecture_id)

    @staticmethod
    def _course_id_query(course_id: str) -> Dict[str, Any]:
        normalized = str(course_id)
        if ObjectId.is_valid(normalized):
            return {"course_id": {"$in": [normalized, ObjectId(normalized)]}}
        return {"course_id": normalized}

    async def add_lecture(self, lecture: LectureModel):
        result = await self.collection.insert_one(
            lecture.model_dump(by_alias=True, exclude_none=True)
        )
        lecture.iid = result.inserted_id
        return lecture.iid

    async def get_lecture_by_lecture_id(self, lecture_id: str) -> LectureModel | None:
        normalized_lecture_id = self._normalize_lecture_id(lecture_id)
        record = await self.collection.find_one({"lecture_id": normalized_lecture_id})
        return LectureModel(**record) if record else None

    async def delete_by_lecture_id(self, lecture_id: str) -> int:
        normalized_lecture_id = self._normalize_lecture_id(lecture_id)
        result = await self.collection.delete_one({"lecture_id": normalized_lecture_id})
        return int(result.deleted_count)

    async def delete_by_course_id(self, course_id: str) -> int:
        result = await self.collection.delete_many(self._course_id_query(course_id))
        return int(result.deleted_count)

    async def get_lectures_by_course(self, course_id: str) -> list[LectureModel]:
        cursor = self.collection.find(self._course_id_query(course_id)).sort("order", 1)
        results = []
        async for doc in cursor:
            results.append(LectureModel(**doc))
        return results

    async def restore_lectures(self, lectures: List[LectureModel]) -> int:
        if not lectures:
            return 0
        ops = [
            UpdateOne(
                {"lecture_id": doc.lecture_id},
                {"$setOnInsert": doc.model_dump(by_alias=True, exclude_none=True, exclude={"iid"})},
                upsert=True,
            )
            for doc in lectures
        ]
        result = await self.collection.bulk_write(ops)
        return int(result.upserted_count)
