from typing import Optional

from temporalio import activity

from services.session.session_service import SessionService
from services.vdb_service.vectordb_service import VDBService
from temporal.constants import to_temporal_error

from .schemas import (
    DeleteCollectionWorkflowInput,
    DeleteCollectionWorkflowResult,
    DeleteSessionDataWorkflowInput,
    DeleteSessionDataWorkflowResult,
    EndSessionWorkflowInput,
    SessionArchivePreparedDTO,
)


class SessionActivities:
    def __init__(
        self,
        session_service: SessionService,
        vdb_service: VDBService,
    ) -> None:
        self.session_service = session_service
        self.vdb_service = vdb_service

    @activity.defn
    async def prepare_session_archive(self, input_dto: EndSessionWorkflowInput) -> SessionArchivePreparedDTO:
        try:
            data = await self.session_service.prepare_archive_data(
                user_id=input_dto.user_id,
                session_id=input_dto.session_id,
            )
            return SessionArchivePreparedDTO(**data)
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def archive_session_vectors(
        self,
        user_id: str,
        session_id: str,
        summary_text: str,
    ) -> Optional[str]:
        try:
            return await self.session_service.archive_session_vectors(
                user_id=user_id,
                session_id=session_id,
                summary_text=summary_text,
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def save_student_persona(self, user_id: str, persona: Optional[str]) -> None:
        try:
            await self.session_service.save_student_persona(user_id=user_id, persona=persona)
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def clear_redis_session(self, user_id: str, session_id: str) -> None:
        try:
            await self.session_service.clear_session_cache(user_id=user_id, session_id=session_id)
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def validate_and_delete_vdb_sessions(
        self,
        input_dto: DeleteSessionDataWorkflowInput,
    ) -> DeleteSessionDataWorkflowResult:
        try:
            if input_dto.scope == "session_vectors":
                if not input_dto.session_id:
                    raise ValueError("session_id is required for session_vectors delete scope")
                raw = await self.session_service.delete_session(
                    user_id=input_dto.user_id,
                    session_id=input_dto.session_id,
                )
                msg = (
                    f"Session '{input_dto.session_id}' vectors have been successfully "
                    "deleted from the vector database."
                )
            else:
                raw = await self.session_service.delete_user_sessions(user_id=input_dto.user_id)
                msg = (
                    f"All session vectors for user '{input_dto.user_id}' have been "
                    "successfully deleted from the vector database."
                )

            return DeleteSessionDataWorkflowResult(
                deleted=True,
                user_id=input_dto.user_id,
                session_id=input_dto.session_id,
                message=msg,
                raw_result=raw,
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def delete_student_persona_mongo(self, user_id: str) -> DeleteSessionDataWorkflowResult:
        try:
            res = await self.session_service.delete_student_persona(user_id)
            return DeleteSessionDataWorkflowResult(
                deleted=res.deleted,
                user_id=res.user_id,
                session_id=None,
                message=res.message,
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def delete_vdb_collection(
        self,
        input_dto: DeleteCollectionWorkflowInput,
    ) -> DeleteCollectionWorkflowResult:
        try:
            res = await self.vdb_service.delete_collection(collection_name=input_dto.collection_name)
            return DeleteCollectionWorkflowResult(
                collection_name=res["collection_name"],
                deleted=bool(res["deleted"]),
            )
        except Exception as exc:
            raise to_temporal_error(exc) from exc
