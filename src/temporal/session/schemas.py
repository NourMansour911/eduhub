from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel


class EndSessionWorkflowInput(BaseModel):
    user_id: str
    session_id: str


class SessionArchivePreparedDTO(BaseModel):
    has_messages: bool
    summary_text: str
    persona: Optional[str] = None


class EndSessionWorkflowResult(BaseModel):
    summary: str
    vdb_record_id: Optional[str] = None


class DeleteSessionDataWorkflowInput(BaseModel):
    scope: Literal["session_vectors", "user_sessions", "user_persona"]
    user_id: str
    session_id: Optional[str] = None


class DeleteSessionDataWorkflowResult(BaseModel):
    deleted: bool
    user_id: str
    session_id: Optional[str] = None
    message: str
    raw_result: Optional[Dict[str, Any]] = None


class DeleteCollectionWorkflowInput(BaseModel):
    collection_name: str


class DeleteCollectionWorkflowResult(BaseModel):
    collection_name: str
    deleted: bool
