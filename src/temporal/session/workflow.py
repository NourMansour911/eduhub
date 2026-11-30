from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from temporal.constants import FAST_DB_RETRY, LLM_RETRY, VDB_DELETE_RETRY, VDB_EMBED_RETRY
    from .activities import SessionActivities
    from .schemas import (
        DeleteCollectionWorkflowInput,
        DeleteCollectionWorkflowResult,
        DeleteSessionDataWorkflowInput,
        DeleteSessionDataWorkflowResult,
        EndSessionWorkflowInput,
        EndSessionWorkflowResult,
        SessionArchivePreparedDTO,
    )


@workflow.defn
class EndSessionWorkflow:
    @workflow.run
    async def run(self, input_dto: EndSessionWorkflowInput) -> EndSessionWorkflowResult:
        prepared: SessionArchivePreparedDTO = await workflow.execute_activity_method(
            SessionActivities.prepare_session_archive,
            input_dto,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=LLM_RETRY,
        )

        if not prepared.has_messages:
            await workflow.execute_activity_method(
                SessionActivities.clear_redis_session,
                args=[input_dto.user_id, input_dto.session_id],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )
            return EndSessionWorkflowResult(summary=prepared.summary_text, vdb_record_id=None)

        vdb_record_id = await workflow.execute_activity_method(
            SessionActivities.archive_session_vectors,
            args=[input_dto.user_id, input_dto.session_id, prepared.summary_text],
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=VDB_EMBED_RETRY,
        )

        await workflow.execute_activity_method(
            SessionActivities.save_student_persona,
            args=[input_dto.user_id, prepared.persona],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=FAST_DB_RETRY,
        )

        # Redis cleanup only runs once Qdrant and MongoDB writes are durable
        await workflow.execute_activity_method(
            SessionActivities.clear_redis_session,
            args=[input_dto.user_id, input_dto.session_id],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=FAST_DB_RETRY,
        )

        return EndSessionWorkflowResult(
            summary=prepared.summary_text,
            vdb_record_id=vdb_record_id,
        )


@workflow.defn
class DeleteSessionDataWorkflow:
    @workflow.run
    async def run(self, input_dto: DeleteSessionDataWorkflowInput) -> DeleteSessionDataWorkflowResult:
        if input_dto.scope == "user_persona":
            return await workflow.execute_activity_method(
                SessionActivities.delete_student_persona_mongo,
                input_dto.user_id,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=FAST_DB_RETRY,
            )

        return await workflow.execute_activity_method(
            SessionActivities.validate_and_delete_vdb_sessions,
            input_dto,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=VDB_DELETE_RETRY,
        )


@workflow.defn
class DeleteCollectionWorkflow:
    @workflow.run
    async def run(self, input_dto: DeleteCollectionWorkflowInput) -> DeleteCollectionWorkflowResult:
        return await workflow.execute_activity_method(
            SessionActivities.delete_vdb_collection,
            input_dto,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=VDB_DELETE_RETRY,
        )
