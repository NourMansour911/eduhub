from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class StoreLectureWorkflowInput(BaseModel):
    url: str
    lecture_id: str
    lecture_name: str
    course_id: str
    course_name: str
    order: Optional[int] = None


class LectureStagingResultDTO(BaseModel):
    staging_path: str
    chunks_count: int
    content_length: int


class StoreLectureWorkflowResult(BaseModel):
    status: str
    lecture_id: str
    chunks_count: int
    summary_levels: List[str] = Field(default_factory=list)


class LectureWorkflowStatusDTO(BaseModel):
    lecture_id: str
    status: str
    stage: str
    chunks_count: int = 0
    vdb_indexed: bool = False
    error: Optional[str] = None


class DeleteLectureWorkflowInput(BaseModel):
    scope: Literal["lecture", "course"]
    target_id: str


class DeleteLectureStageDTO(BaseModel):
    staging_path: str
    deleted_count: int


class DeleteLectureWorkflowResult(BaseModel):
    deleted_count: int
