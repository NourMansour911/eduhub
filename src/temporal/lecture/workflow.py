import asyncio
from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from temporal.constants import (
        FAST_DB_RETRY,
        HEAVY_LLM_RETRY,
        OCR_RETRY,
        SAGA_COMPENSATION_RETRY,
        VDB_DELETE_RETRY,
        VDB_EMBED_RETRY,
    )
    from .activities import LectureActivities
    from .schemas import (
        DeleteLectureStageDTO,
        DeleteLectureWorkflowInput,
        DeleteLectureWorkflowResult,
        LectureStagingResultDTO,
        LectureWorkflowStatusDTO,
        StoreLectureWorkflowInput,
        StoreLectureWorkflowResult,
    )


@workflow.defn
class StoreLectureWorkflow:
    def __init__(self) -> None:
        self._lecture_id: str = ""
        self._status: str = "initialized"
        self._stage: str = "pending"
        self._chunks_count: int = 0
        self._vdb_indexed: bool = False
        self._error: str | None = None

    @workflow.query
    def get_status(self) -> LectureWorkflowStatusDTO:
        return LectureWorkflowStatusDTO(
            lecture_id=self._lecture_id,
            status=self._status,
            stage=self._stage,
            chunks_count=self._chunks_count,
            vdb_indexed=self._vdb_indexed,
            error=self._error,
        )

    @workflow.run
    async def run(self, payload: StoreLectureWorkflowInput) -> StoreLectureWorkflowResult:
        self._lecture_id = payload.lecture_id
        self._status = "running"
        self._stage = "checking_duplicates"
        workflow.logger.info(f"Starting StoreLectureWorkflow for lecture_id='{payload.lecture_id}'")

        await workflow.execute_activity_method(
            LectureActivities.check_lecture_not_exists,
            payload.lecture_id,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=FAST_DB_RETRY,
        )

        self._stage = "parsing_and_chunking"
        staging: LectureStagingResultDTO = await workflow.execute_activity_method(
            LectureActivities.parse_and_stage_lecture,
            payload,
            start_to_close_timeout=timedelta(minutes=10),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=OCR_RETRY,
        )
        self._chunks_count = staging.chunks_count

        async def _index_vdb() -> int:
            count = await workflow.execute_activity_method(
                LectureActivities.embed_and_index_vdb,
                args=[payload, staging.staging_path],
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(seconds=45),
                retry_policy=VDB_EMBED_RETRY,
            )
            # Mark indexed immediately so parallel summary failure still triggers Saga rollback
            if count > 0:
                self._vdb_indexed = True
            return count

        async def _summarize() -> dict[str, str]:
            return await workflow.execute_activity_method(
                LectureActivities.generate_lecture_summaries,
                args=[payload, staging.staging_path],
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=HEAVY_LLM_RETRY,
            )

        try:
            self._stage = "indexing_and_summarizing"
            indexed_count, summaries = await asyncio.gather(_index_vdb(), _summarize())

            self._stage = "saving_mongo"
            await workflow.execute_activity_method(
                LectureActivities.save_lecture_mongo,
                args=[payload, staging.staging_path, summaries],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )

            self._status = "completed"
            self._stage = "completed"
            return StoreLectureWorkflowResult(
                status="success",
                lecture_id=payload.lecture_id,
                chunks_count=indexed_count,
                summary_levels=sorted(list(summaries.keys())),
            )
        except Exception as exc:
            self._error = str(exc)
            if self._vdb_indexed:
                workflow.logger.warning(
                    f"StoreLectureWorkflow rolling back Qdrant vectors for lecture_id='{payload.lecture_id}': {exc}"
                )
                self._stage = "rolling_back_vdb"
                await workflow.execute_activity_method(
                    LectureActivities.rollback_qdrant_lecture,
                    payload.lecture_id,
                    start_to_close_timeout=timedelta(minutes=2),
                    retry_policy=SAGA_COMPENSATION_RETRY,
                )
                self._status = "rolled_back"
                self._vdb_indexed = False
            else:
                self._status = "failed"
            raise
        finally:
            await workflow.execute_activity_method(
                LectureActivities.cleanup_lecture_staging,
                staging.staging_path,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )


@workflow.defn
class DeleteLectureWorkflow:
    @workflow.run
    async def run(self, input_dto: DeleteLectureWorkflowInput) -> DeleteLectureWorkflowResult:
        staged: DeleteLectureStageDTO = await workflow.execute_activity_method(
            LectureActivities.snapshot_and_delete_mongo_lectures,
            input_dto,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=FAST_DB_RETRY,
        )

        try:
            await workflow.execute_activity_method(
                LectureActivities.delete_qdrant_lecture_vectors,
                input_dto,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=VDB_DELETE_RETRY,
            )
            return DeleteLectureWorkflowResult(deleted_count=staged.deleted_count)
        except Exception as exc:
            workflow.logger.warning(
                f"DeleteLectureWorkflow restoring Mongo snapshot after Qdrant delete failure: {exc}"
            )
            await workflow.execute_activity_method(
                LectureActivities.restore_mongo_lectures,
                staged.staging_path,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=SAGA_COMPENSATION_RETRY,
            )
            raise
        finally:
            await workflow.execute_activity_method(
                LectureActivities.cleanup_lecture_staging,
                staged.staging_path,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )
