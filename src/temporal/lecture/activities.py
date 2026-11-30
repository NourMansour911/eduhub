from typing import Dict

from temporalio import activity
from temporalio.exceptions import ApplicationError

from dtos.vdb_payload_dto import VDBChunkPayload
from enums.vdb_collection_enum import VDBCollectionEnum
from helpers.logger import get_logger
from models import LectureModel
from services.chunking.chunking_service import ChunkingService
from services.embedding.embedding_service import ChunkEmbeddingService
from services.lectures.lecture_service import LectureService
from services.summarize.summarize_service import SummarizeService
from services.vdb_service.vectordb_service import VDBService
from temporal.constants import to_temporal_error
from temporal.staging import cleanup_staging_file, load_staging_json, save_staging_json

from .schemas import (
    DeleteLectureStageDTO,
    DeleteLectureWorkflowInput,
    LectureStagingResultDTO,
    StoreLectureWorkflowInput,
)

logger = get_logger(__name__)

_EMBED_BATCH_SIZE = 25


class LectureActivities:
    def __init__(
        self,
        lecture_service: LectureService,
        chunking_service: ChunkingService,
        embedding_service: ChunkEmbeddingService,
        vdb_service: VDBService,
        summarize_service: SummarizeService,
        storage_path: str,
    ) -> None:
        self.lecture_service = lecture_service
        self.chunking_service = chunking_service
        self.embedding_service = embedding_service
        self.vdb_service = vdb_service
        self.summarize_service = summarize_service
        self.storage_path = storage_path

    @activity.defn
    async def check_lecture_not_exists(self, lecture_id: str) -> None:
        try:
            exists = await self.lecture_service.check_lecture_exists(lecture_id)
        except Exception as exc:
            raise to_temporal_error(exc) from exc

        if exists:
            raise ApplicationError(
                f"Lecture '{lecture_id}' already exists.",
                {
                    "status_code": 409,
                    "error_code": "LECTURE_CONFLICT",
                    "details": {"lecture_id": lecture_id},
                },
                type="LectureConflictError",
                non_retryable=True,
            )

    @activity.defn
    async def parse_and_stage_lecture(self, payload: StoreLectureWorkflowInput) -> LectureStagingResultDTO:
        try:
            prepared_content = await self.lecture_service.prepare_lecture_content(
                payload.url,
                heartbeat_callback=lambda: activity.heartbeat("parsing_pdf"),
            )
            raw_content = getattr(prepared_content, "content", "") or ""
            if not raw_content.strip():
                raise ApplicationError(
                    "Parsed lecture content is empty.",
                    {
                        "status_code": 400,
                        "error_code": "LECTURE_VALIDATION_ERROR",
                        "details": {"lecture_id": payload.lecture_id, "url": payload.url},
                    },
                    type="LectureValidationError",
                    non_retryable=True,
                )

            chunk_payloads = await self.chunking_service.process_azure_analyze_result(
                prepared_content=prepared_content,
                lecture_id=payload.lecture_id,
                course_id=payload.course_id,
                lecture_name=payload.lecture_name,
                course_name=payload.course_name,
                lecture_order=payload.order,
            )

            staging_path = save_staging_json(
                self.storage_path,
                "lecture",
                payload.lecture_id,
                {
                    "content": raw_content,
                    "chunks": [c.model_dump(mode="json") for c in chunk_payloads],
                },
            )
            return LectureStagingResultDTO(
                staging_path=staging_path,
                chunks_count=len(chunk_payloads),
                content_length=len(raw_content),
            )
        except ApplicationError:
            raise
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def embed_and_index_vdb(self, payload: StoreLectureWorkflowInput, staging_path: str) -> int:
        try:
            staged = load_staging_json(staging_path)
            chunk_payloads = [VDBChunkPayload.model_validate(item) for item in staged.get("chunks", [])]
            if not chunk_payloads:
                return 0

            collection_name = VDBCollectionEnum.LECTURES.value
            total_indexed = 0

            for start in range(0, len(chunk_payloads), _EMBED_BATCH_SIZE):
                batch = chunk_payloads[start : start + _EMBED_BATCH_SIZE]
                texts, vectors, ids, metas = await self.embedding_service.embed_chunks(batch)
                if texts and vectors:
                    await self.vdb_service.store_batch(
                        collection_name=collection_name,
                        batch_size=len(texts),
                        texts=texts,
                        vectors=vectors,
                        record_ids=ids,
                        metadatas=metas,
                        use_bm25=True,
                        fields_for_indexing=[
                            {"name": "lecture_id", "type": str},
                            {"name": "course_id", "type": str},
                        ],
                    )
                    total_indexed += len(texts)
                activity.heartbeat(f"indexed {total_indexed}/{len(chunk_payloads)}")

            logger.info(
                "Stored %d chunks in VDB",
                total_indexed,
                extra={"lecture_id": payload.lecture_id, "collection": collection_name},
            )
            return total_indexed
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def generate_lecture_summaries(
        self,
        payload: StoreLectureWorkflowInput,
        staging_path: str,
    ) -> Dict[str, str]:
        try:
            staged = load_staging_json(staging_path)
            raw_content = staged["content"]
            return await self.summarize_service.generate_all_summaries(
                lecture_content=raw_content,
                lecture_id=payload.lecture_id,
                course_id=payload.course_id,
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def save_lecture_mongo(
        self,
        payload: StoreLectureWorkflowInput,
        staging_path: str,
        summaries: Dict[str, str],
    ) -> str:
        try:
            staged = load_staging_json(staging_path)
            raw_content = staged["content"]
            lecture = LectureModel(
                lecture_id=payload.lecture_id,
                lecture_name=payload.lecture_name,
                course_id=payload.course_id,
                course_name=payload.course_name,
                summaries=summaries,
                content=raw_content,
                order=payload.order,
            )
            await self.lecture_service.add_lecture(lecture)
            return lecture.lecture_id
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def rollback_qdrant_lecture(self, lecture_id: str) -> None:
        try:
            await self.lecture_service.delete_vdb_lectures("lecture", lecture_id)
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def cleanup_lecture_staging(self, staging_path: str) -> None:
        cleanup_staging_file(staging_path)

    @activity.defn
    async def snapshot_and_delete_mongo_lectures(
        self,
        input_dto: DeleteLectureWorkflowInput,
    ) -> DeleteLectureStageDTO:
        try:
            snapshots = await self.lecture_service.snapshot_and_delete_mongo(
                input_dto.scope,
                input_dto.target_id,
            )
            staging_path = save_staging_json(
                self.storage_path,
                f"delete_{input_dto.scope}",
                input_dto.target_id,
                snapshots,
            )
            return DeleteLectureStageDTO(
                staging_path=staging_path,
                deleted_count=len(snapshots),
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def delete_qdrant_lecture_vectors(self, input_dto: DeleteLectureWorkflowInput) -> None:
        try:
            await self.lecture_service.delete_vdb_lectures(
                input_dto.scope,
                input_dto.target_id,
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def restore_mongo_lectures(self, staging_path: str) -> int:
        try:
            snapshots = load_staging_json(staging_path)
            return await self.lecture_service.restore_mongo_lectures(snapshots)
        except Exception as exc:
            raise to_temporal_error(exc) from exc
