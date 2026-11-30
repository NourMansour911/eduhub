from typing import Optional

from pydantic import BaseModel, Field

from models import LectureModel


class LectureStoreRequest(BaseModel):
    url: str = Field(..., description="url of the lecture content to be processed ")
    lecture_id: str = Field(..., description="Unique identifier for the lecture.")
    lecture_name: str = Field(..., description="Display name/title of the lecture.")
    course_id: str = Field(..., description="The course/material id this lecture belongs to.")
    course_name: str = Field(..., description="The course/material name this lecture belongs to.")
    order: Optional[int] = Field(None, description="Optional lecture order within the course.")


class LectureStoreResponse(BaseModel):
    status: str = Field(..., description="Operation status.")
    lecture_id: str = Field(..., description="Stored lecture identifier.")


class LectureStoreAcceptedResponse(BaseModel):
    status: str = Field(default="accepted", description="Async workflow dispatch status.")
    lecture_id: str = Field(..., description="Target lecture identifier.")
    workflow_id: str = Field(..., description="Temporal workflow identifier for tracking progress.")


class LectureStatusResponse(BaseModel):
    lecture_id: str = Field(..., description="Target lecture identifier.")
    workflow_id: str = Field(..., description="Temporal workflow identifier.")
    status: str = Field(..., description="Current workflow execution status.")
    stage: str = Field(..., description="Current ingestion stage.")
    chunks_count: int = Field(default=0, description="Number of extracted chunks.")
    vdb_indexed: bool = Field(default=False, description="Whether vectors are indexed in Qdrant.")
    error: Optional[str] = Field(default=None, description="Failure details if workflow failed or rolled back.")




class LectureListResponse(BaseModel):
    items: list[LectureModel] = Field(..., description="List of lectures.")


class DeleteLectureResponse(BaseModel):
    deleted_count: int = Field(..., description="Number of deleted documents.")


class DeleteLectureByIdRequest(BaseModel):
    lecture_id: str = Field(..., description="Delete a single lecture by lecture_id.")


class DeleteLectureBycourseIdRequest(BaseModel):
    course_id: str = Field(..., description="Delete all lectures for a course_id.")
