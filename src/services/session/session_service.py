from typing import Any, Dict, List, Optional
import uuid

from langchain_core.runnables import Runnable

from core.plans import PLANS
from dtos.redis_session_dto import RedisSessionDTO
from dtos.session_archive_metadata_dto import SessionArchiveMetadataDTO
from dtos.vdb_payload_dto import VDBChunkPayload
from enums.vdb_collection_enum import VDBCollectionEnum
from helpers.logger import get_logger
from integrations.litellm_admin import LiteLLMAdminClient
from integrations.redis_provider import RedisProvider
from repositories.student_persona_repo import StudentPersonaRepo
from schemas.assistant_schema import DeletePersonaResponse
from schemas.session_schema import (
    SessionEndResponse,
    SessionRequest,
    SessionStartResponse,
    UpdateUserPlanResponse,
)
from services.embedding.embedding_service import ChunkEmbeddingService
from services.service_exceptions import NotFoundError, ProcessingError, ValidationError
from services.vdb_service.vectordb_service import VDBService

from .session_exceptions import (
    SessionNotFoundError,
    SessionProcessingError,
    SessionValidationError,
)

logger = get_logger(__name__)


class SessionService:
    COLLECTION_NAME = VDBCollectionEnum.SESSIONS.value

    def __init__(
        self,
        redis_provider: RedisProvider,
        embedding_service: ChunkEmbeddingService,
        vdb_service: VDBService,
        student_persona_repo: StudentPersonaRepo,
        litellm_admin: Optional[LiteLLMAdminClient] = None,
        summary_chain: Optional[Runnable] = None,
    ):
        self.redis_provider = redis_provider
        self.embedding_service = embedding_service
        self.vdb_service = vdb_service
        self.student_persona_repo = student_persona_repo
        self.litellm_admin = litellm_admin
        self.summary_chain = summary_chain

    async def start_session(self, request: SessionRequest) -> SessionStartResponse:
        user_id = request.user_id
        session_id = request.session_id
        plan_name = request.plan

        collection = await self.redis_provider.get_collection(user_id=user_id, session_id=session_id)
        if collection:
            raise SessionProcessingError(
                message="Session already exists",
                details={"user_id": user_id, "session_id": session_id},
            )
        persona_doc = await self.student_persona_repo.get_persona_by_student_id(user_id)
        persona_str = persona_doc.persona if persona_doc else None

        collection = RedisSessionDTO(user_id=user_id, persona=persona_str, plan=plan_name)
        await self.redis_provider.save_collection(collection, session_id=session_id)

        if self.litellm_admin:
            await self.litellm_admin.sync_user_budget(user_id=user_id, plan_name=plan_name)

        return SessionStartResponse(
            cache_key=self.redis_provider.build_collection_key(user_id=user_id, session_id=session_id),
        )

    async def update_user_plan(self, user_id: str, plan: str) -> UpdateUserPlanResponse:
        if not plan or not str(plan).strip():
            raise SessionValidationError(
                message="Plan name is required to update user plan.",
                details={"user_id": user_id, "plan": plan},
            )
        normalized_plan = str(plan).lower().strip()
        if normalized_plan not in PLANS:
            raise SessionValidationError(
                message=f"Invalid plan '{plan}'. Allowed plans are: {list(PLANS.keys())}",
                details={"user_id": user_id, "plan": plan, "allowed_plans": list(PLANS.keys())},
            )

        litellm_synced = False
        if self.litellm_admin:
            litellm_synced = await self.litellm_admin.sync_user_budget(user_id=user_id, plan_name=normalized_plan)

        updated_count = await self.redis_provider.update_user_sessions_plan(user_id=user_id, plan=normalized_plan)
        logger.info(
            "User plan updated for '%s': plan=%s, litellm_synced=%s, active_sessions_updated=%d",
            user_id,
            normalized_plan,
            litellm_synced,
            updated_count,
        )
        return UpdateUserPlanResponse(
            user_id=user_id,
            plan=normalized_plan,
            litellm_synced=litellm_synced,
            active_sessions_updated=updated_count,
            message=(
                f"Plan successfully updated to '{normalized_plan}' for user '{user_id}'. "
                f"Active sessions updated: {updated_count}."
            ),
        )

    async def prepare_archive_data(self, user_id: str, session_id: str) -> Dict[str, Any]:
        collection = await self.redis_provider.get_collection(user_id=user_id, session_id=session_id)
        if collection is None:
            raise SessionNotFoundError(
                message="Session not found",
                details={"user_id": user_id, "session_id": session_id},
            )

        messages = collection.messages or []
        if not messages:
            logger.info("No messages found in session. Skipping VDB archival.")
            return {
                "has_messages": False,
                "summary_text": "No messages to summarize.",
                "persona": collection.persona,
            }

        summary_text = collection.summary
        if not summary_text:
            rendered_text = self._build_session_text(messages)
            if self.summary_chain is not None:
                logger.info("Running summary not found in Redis; generating summary via summary_chain.")
                summary_text = await self.summary_chain.ainvoke(
                    {"old_summary": "", "new_messages": rendered_text},
                    config={"run_name": "End Session Summary Chain"},
                )
            else:
                logger.info("Running summary not found in Redis; using formatted transcript text.")
                summary_text = rendered_text

        return {
            "has_messages": True,
            "summary_text": summary_text,
            "persona": collection.persona,
        }

    async def archive_session_vectors(
        self,
        user_id: str,
        session_id: str,
        summary_text: str,
    ) -> Optional[str]:
        archive_metadata = SessionArchiveMetadataDTO(
            chunk_id=str(uuid.uuid5(uuid.NAMESPACE_DNS, f"session:{user_id}:{session_id}")),
            user_id=user_id,
            session_id=session_id,
        )
        payload = VDBChunkPayload(
            text=summary_text,
            metadata=archive_metadata.model_dump(mode="json"),
        )

        try:
            texts, vectors, ids, metas = await self.embedding_service.embed_chunks(
                [payload],
                document_type="session",
            )
            await self.vdb_service.store_batch(
                collection_name=self.COLLECTION_NAME,
                batch_size=1,
                texts=texts,
                vectors=vectors,
                record_ids=ids,
                metadatas=metas,
                use_bm25=True,
                fields_for_indexing=[
                    {"name": "user_id", "type": str},
                    {"name": "session_id", "type": str},
                    {"name": "archived_at", "type": str},
                ],
            )
        except Exception as exc:
            raise SessionProcessingError(
                message="Failed to archive session into the vector database",
                details={
                    "user_id": user_id,
                    "session_id": session_id,
                    "error": str(exc),
                },
            ) from exc

        return ids[0] if ids else None

    async def save_student_persona(self, user_id: str, persona: Optional[str]) -> None:
        if not persona:
            return
        try:
            await self.student_persona_repo.upsert_persona(user_id, persona)
            logger.info("Persona upserted to MongoDB for student_id: %s", user_id)
        except Exception as exc:
            raise SessionProcessingError(
                message="Failed to persist student persona to MongoDB",
                details={"user_id": user_id, "error": str(exc)},
            ) from exc

    async def clear_session_cache(self, user_id: str, session_id: str) -> None:
        await self.redis_provider.clear_session_collection(user_id=user_id, session_id=session_id)

    async def end_session(self, request: SessionRequest) -> SessionEndResponse:
        data = await self.prepare_archive_data(request.user_id, request.session_id)
        if not data["has_messages"]:
            await self.clear_session_cache(request.user_id, request.session_id)
            return SessionEndResponse(summary=data["summary_text"], vdb_record_id=None)

        vdb_record_id = await self.archive_session_vectors(
            user_id=request.user_id,
            session_id=request.session_id,
            summary_text=data["summary_text"],
        )
        await self.save_student_persona(request.user_id, data["persona"])
        await self.clear_session_cache(request.user_id, request.session_id)

        return SessionEndResponse(
            summary=data["summary_text"],
            vdb_record_id=vdb_record_id,
        )

    async def validate_vdb_delete_target(
        self,
        user_id: str,
        session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clean_user = (user_id or "").strip()
        if not clean_user:
            raise SessionValidationError(
                message="user_id is required.",
                details={"user_id": user_id},
            )

        if session_id is not None:
            clean_session = (session_id or "").strip()
            if not clean_session:
                raise SessionValidationError(
                    message="Both user_id and session_id are required to delete a session.",
                    details={"user_id": user_id, "session_id": session_id},
                )
            if await self.redis_provider.is_session_active(clean_user, clean_session):
                raise SessionProcessingError(
                    message=(
                        f"Cannot delete session '{clean_session}' for user '{clean_user}' because the session is currently active. "
                        "You must end the session first using the /session/{{user_id}}/{{session_id}}/end endpoint before deleting it from the vector database."
                    ),
                    details={"user_id": clean_user, "session_id": clean_session, "reason": "session_is_active"},
                )
            filters = [
                {"field": "session_id", "value": clean_session, "op": "eq"},
                {"field": "user_id", "value": clean_user, "op": "eq"},
            ]
            not_found_msg = f"Session '{clean_session}' for user '{clean_user}' was not found in the vector database."
            detail_ctx = {"user_id": clean_user, "session_id": clean_session}
        else:
            if await self.redis_provider.has_active_sessions(clean_user):
                raise SessionProcessingError(
                    message=(
                        f"Cannot delete sessions for user '{clean_user}' because there are active sessions. "
                        "You must end all active sessions first before deleting them from the vector database."
                    ),
                    details={"user_id": clean_user, "reason": "user_has_active_sessions"},
                )
            filters = [{"field": "user_id", "value": clean_user, "op": "eq"}]
            not_found_msg = f"No sessions were found for user '{clean_user}' in the vector database."
            detail_ctx = {"user_id": clean_user}

        collection_exists = await self.vdb_service.vdb_client.is_collection_existed(self.COLLECTION_NAME)
        if not collection_exists:
            raise SessionNotFoundError(message=not_found_msg, details=detail_ctx)

        try:
            existing_chunks = await self.vdb_service.vdb_client.get_collection_chunks(
                collection_name=self.COLLECTION_NAME,
                limit=1,
                filters=filters,
            )
        except Exception as exc:
            logger.exception("Failed to query session existence in the vector database")
            raise SessionProcessingError(
                message="An unexpected error occurred while checking session existence in the vector database.",
                details={**detail_ctx, "error": str(exc)},
            ) from exc

        if not existing_chunks.get("chunks"):
            raise SessionNotFoundError(message=not_found_msg, details=detail_ctx)

        return filters

    async def delete_vdb_sessions_by_filters(
        self,
        filters: List[Dict[str, Any]],
        detail_ctx: Dict[str, Any],
    ) -> Dict[str, Any]:
        try:
            delete_result = await self.vdb_service.delete_by_filter(
                collection_name=self.COLLECTION_NAME,
                filters=filters,
            )
            logger.info("Delete session vectors from the vector database completed. Result: %s", delete_result)
            return delete_result
        except Exception as exc:
            logger.exception("Failed to delete session vectors from the vector database")
            raise SessionProcessingError(
                message="An unexpected error occurred while deleting session vectors from the vector database.",
                details={**detail_ctx, "error": str(exc)},
            ) from exc

    async def delete_session(self, user_id: str, session_id: str) -> Dict[str, Any]:
        logger.info("Session deletion from Qdrant initiated. user_id: %s | session_id: %s", user_id, session_id)
        filters = await self.validate_vdb_delete_target(user_id=user_id, session_id=session_id)
        return await self.delete_vdb_sessions_by_filters(
            filters=filters,
            detail_ctx={"user_id": user_id, "session_id": session_id},
        )

    async def delete_user_sessions(self, user_id: str) -> Dict[str, Any]:
        logger.info("Delete all sessions initiated for user_id: %s", user_id)
        filters = await self.validate_vdb_delete_target(user_id=user_id, session_id=None)
        return await self.delete_vdb_sessions_by_filters(
            filters=filters,
            detail_ctx={"user_id": user_id},
        )

    async def delete_student_persona(self, user_id: str) -> DeletePersonaResponse:
        return await delete_student_persona_record(
            user_id=user_id,
            redis_provider=self.redis_provider,
            student_persona_repo=self.student_persona_repo,
        )

    def _build_session_text(self, messages: List[Dict[str, Any]]) -> str:
        rendered_messages: List[str] = []
        for index, message in enumerate(messages, start=1):
            role = str(message.get("role", "message")).strip() or "message"
            content = message.get("content")
            if content is None:
                content = message.get("text")
            if content is None:
                content = str(message)

            rendered_messages.append(f"{index}. {role}: {content}")

        return "\n".join(rendered_messages)


async def delete_student_persona_record(
    user_id: str,
    redis_provider: RedisProvider,
    student_persona_repo: StudentPersonaRepo,
) -> DeletePersonaResponse:
    clean_user = (user_id or "").strip()
    if not clean_user:
        raise ValidationError(
            message="User ID is required.",
            details={"user_id": user_id},
        )

    logger.info("Persona deletion request initiated for user: %s", clean_user)

    try:
        has_active = await redis_provider.has_active_sessions(clean_user)
        if has_active:
            raise SessionProcessingError(
                message=(
                    f"Cannot delete persona for user '{clean_user}' because there are active sessions running in Redis. "
                    "Please end all active sessions first using the session router, then try again."
                ),
                details={"user_id": clean_user, "reason": "active_sessions_exist"},
            )

        persona_doc = await student_persona_repo.get_persona_by_student_id(clean_user)
        if persona_doc is None:
            raise NotFoundError(
                message=f"No persona found for user '{clean_user}' to delete.",
                details={"user_id": clean_user},
            )

        deleted = await student_persona_repo.delete_persona(clean_user)
        if not deleted:
            raise ProcessingError(
                message=f"Failed to delete persona for user '{clean_user}'.",
                details={"user_id": clean_user},
            )

        logger.info("Successfully deleted persona for user: %s", clean_user)
        return DeletePersonaResponse(
            user_id=clean_user,
            deleted=True,
            message=f"Persona for user '{clean_user}' has been successfully deleted.",
        )
    except (NotFoundError, ProcessingError, ValidationError, SessionProcessingError):
        raise
    except Exception as exc:
        logger.exception("Unexpected error while deleting persona for user %s", clean_user)
        raise ProcessingError(
            message="An unexpected error occurred during persona deletion.",
            details={"user_id": clean_user, "error": str(exc)},
        ) from exc
