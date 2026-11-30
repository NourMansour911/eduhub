import asyncio
from typing import Any, Callable, Dict, List, Literal, Optional

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeDocumentRequest, DocumentContentFormat
from pymongo.errors import DuplicateKeyError

from enums.vdb_collection_enum import VDBCollectionEnum
from helpers.logger import get_logger
from models import LectureModel
from repositories.lecture_repo import LectureRepo
from schemas import (
    DeleteLectureByIdRequest,
    DeleteLectureBycourseIdRequest,
    DeleteLectureResponse,
    LectureListResponse,
)
from services.vdb_service.vectordb_service import VDBService

from .lecture_exceptions import (
    LectureConflictError,
    LectureNotFoundError,
    LectureServiceException,
)

logger = get_logger(__name__)

DeleteScope = Literal["lecture", "course"]


class LectureService:
    def __init__(
        self,
        lecture_repo: LectureRepo,
        doc_intelligence_client: DocumentIntelligenceClient,
        vdb_service: VDBService,
    ):
        self.lecture_repo = lecture_repo
        self.doc_intelligence_client = doc_intelligence_client
        self.vdb_service = vdb_service

    async def prepare_lecture_content(
        self,
        pdf_url: str,
        heartbeat_callback: Optional[Callable[[], None]] = None,
        poll_interval_seconds: float = 2.0,
    ):
        try:
            poller = await asyncio.to_thread(
                self.doc_intelligence_client.begin_analyze_document,
                model_id="prebuilt-layout",
                body=AnalyzeDocumentRequest(url_source=pdf_url),
                output_content_format=DocumentContentFormat.MARKDOWN,
            )

            while not await asyncio.to_thread(poller.done):
                if heartbeat_callback is not None:
                    heartbeat_callback()
                await asyncio.sleep(poll_interval_seconds)

            return await asyncio.to_thread(poller.result)
        except Exception as exc:
            raise LectureServiceException(
                details={"operation": "prepare_lecture_content", "error": str(exc), "pdf_url": pdf_url}
            ) from exc

    async def check_lecture_exists(self, lecture_id: str) -> bool:
        try:
            return (await self.lecture_repo.get_lecture_by_lecture_id(lecture_id)) is not None
        except Exception as exc:
            raise LectureServiceException(
                details={"operation": "check_lecture_exists", "lecture_id": lecture_id, "error": str(exc)}
            ) from exc

    async def add_lecture(self, lecture: LectureModel):
        try:
            return await self.lecture_repo.add_lecture(lecture)
        except DuplicateKeyError as exc:
            raise LectureConflictError(details={"lecture_id": lecture.lecture_id, "error": str(exc)})
        except Exception as exc:
            raise LectureServiceException(details={"operation": "store_lecture", "error": str(exc)}) from exc

    async def get_lecture(self, lecture_id: str) -> LectureModel:
        try:
            lecture = await self.lecture_repo.get_lecture_by_lecture_id(lecture_id)
        except Exception as exc:
            raise LectureServiceException(details={"operation": "get_lecture", "error": str(exc)}) from exc
        if not lecture:
            raise LectureNotFoundError(details={"lecture_id": lecture_id})

        return lecture

    async def get_lecture_content(self, lecture_id: str) -> str:
        try:
            lecture = await self.get_lecture(lecture_id)
            return lecture.content
        except LectureNotFoundError:
            raise
        except Exception as exc:
            raise LectureServiceException(
                details={"operation": "get_lecture_content", "lecture_id": lecture_id, "error": str(exc)}
            ) from exc

    async def get_lectures_by_course(self, course_id: str) -> LectureListResponse:
        try:
            lectures = await self.lecture_repo.get_lectures_by_course(course_id)
        except Exception as exc:
            raise LectureServiceException(details={"operation": "get_lectures_by_course", "error": str(exc)}) from exc
        return LectureListResponse(items=lectures)

    async def snapshot_and_delete_mongo(self, scope: DeleteScope, target_id: str) -> List[Dict[str, Any]]:
        detail_key = "lecture_id" if scope == "lecture" else "course_id"
        try:
            if scope == "lecture":
                doc = await self.lecture_repo.get_lecture_by_lecture_id(target_id)
                docs = [doc] if doc else []
            else:
                docs = await self.lecture_repo.get_lectures_by_course(target_id)
        except Exception as exc:
            raise LectureServiceException(
                details={"operation": f"snapshot_{scope}", detail_key: target_id, "error": str(exc)}
            ) from exc

        if not docs:
            raise LectureNotFoundError(details={detail_key: target_id})

        snapshots = [doc.model_dump(mode="json") for doc in docs]

        try:
            if scope == "lecture":
                deleted_count = await self.lecture_repo.delete_by_lecture_id(target_id)
            else:
                deleted_count = await self.lecture_repo.delete_by_course_id(target_id)
        except Exception as exc:
            raise LectureServiceException(
                details={"operation": f"delete_{scope}", detail_key: target_id, "error": str(exc)}
            ) from exc

        if deleted_count == 0:
            raise LectureNotFoundError(details={detail_key: target_id})

        return snapshots

    async def restore_mongo_lectures(self, snapshots: List[Dict[str, Any]]) -> int:
        if not snapshots:
            return 0
        try:
            models = [LectureModel.model_validate(item) for item in snapshots]
            return await self.lecture_repo.restore_lectures(models)
        except Exception as exc:
            raise LectureServiceException(
                message="Failed to restore lecture documents during compensation",
                details={"count": len(snapshots), "error": str(exc)},
            ) from exc

    async def delete_vdb_lectures(self, scope: DeleteScope, target_id: str) -> None:
        field_name = "lecture_id" if scope == "lecture" else "course_id"
        try:
            await self.vdb_service.delete_by_filter(
                collection_name=VDBCollectionEnum.LECTURES.value,
                filters=[{"field": field_name, "value": target_id, "op": "eq"}],
            )
        except Exception as exc:
            logger.error(
                "Failed to delete %s vectors from vector DB",
                scope,
                extra={field_name: target_id, "error": str(exc)},
            )
            raise LectureServiceException(
                message=f"Failed to delete {scope} vectors from vector database",
                details={field_name: target_id, "error": str(exc)},
            ) from exc

    async def _delete_by_scope(self, scope: DeleteScope, target_id: str) -> DeleteLectureResponse:
        snapshots = await self.snapshot_and_delete_mongo(scope, target_id)
        try:
            await self.delete_vdb_lectures(scope, target_id)
        except Exception:
            try:
                await self.restore_mongo_lectures(snapshots)
            except Exception as comp_exc:
                logger.error(
                    "Compensation restore failed for %s=%s: %s",
                    scope,
                    target_id,
                    comp_exc,
                    exc_info=True,
                )
            raise
        return DeleteLectureResponse(deleted_count=len(snapshots))

    async def delete_lecture(self, payload: DeleteLectureByIdRequest) -> DeleteLectureResponse:
        return await self._delete_by_scope("lecture", payload.lecture_id)

    async def delete_lectures_by_course(self, payload: DeleteLectureBycourseIdRequest) -> DeleteLectureResponse:
        return await self._delete_by_scope("course", payload.course_id)
