from fastapi import APIRouter, Depends, Path
from temporalio.client import Client

from core import Settings, get_settings
from helpers.logger import get_logger
from services.vdb_service.vectordb_service import VDBService
from core.request_dependencies import get_temporal_client, get_vdb_service
from temporal.client import execute_durable_workflow
from temporal.constants import delete_collection_wf_id
from temporal.session.schemas import DeleteCollectionWorkflowInput, DeleteCollectionWorkflowResult
from temporal.session.workflow import DeleteCollectionWorkflow
from schemas.vectordb_schema import (
    CollectionChunksResponse,
    ChunksQuerySchema,
    DeleteCollectionResponse,
    VDBSearchRequest,
    VDBSearchResponse,
)


logger = get_logger(__name__)

vectordb_route = APIRouter(
    prefix="/vdb/{collection_name}",
    tags=["VectorDB"],
)


@vectordb_route.post(
    "/search",
    response_model=VDBSearchResponse,
    summary="Search collection",
    description="Searches the vector collection using semantic + keyword retrieval with optional reranking.",
)
async def search_collection(
    body: VDBSearchRequest,
    collection_name: str = Path(..., description="Vector collection name."),
    vdb_service: VDBService = Depends(get_vdb_service),
):
    return await vdb_service.search_api(collection_name=collection_name, body=body)


@vectordb_route.get(
    "/info",
    summary="Get collection info",
    description="Returns the underlying vector collection information.",
    response_description="Collection metadata and info payload.",
)
async def get_collection_info(
    collection_name: str = Path(..., description="Vector collection name."),
    vdb_service: VDBService = Depends(get_vdb_service),
):
    return await vdb_service.get_collection_info(collection_name=collection_name)


@vectordb_route.get(
    "/chunks",
    response_model=CollectionChunksResponse,
    summary="List collection chunks",
    description="Returns paginated chunks from the vector collection.",
    response_description="Paginated chunk list.",
)
async def get_collection_chunks(
    collection_name: str = Path(..., description="Vector collection name."),
    query: ChunksQuerySchema = Depends(),
    vdb_service: VDBService = Depends(get_vdb_service),
):
    return await vdb_service.get_chunks(
        collection_name=collection_name,
        page=query.page,
        limit=query.limit,
        text_limit=query.text_limit,
    )


@vectordb_route.delete(
    "",
    response_model=DeleteCollectionResponse,
    summary="Delete collection",
    description="Durably deletes the vector collection and its shared BM25 snapshot.",
    response_description="Deletion result payload.",
)
async def delete_collection(
    collection_name: str = Path(..., description="Vector collection name."),
    temporal_client: Client = Depends(get_temporal_client),
    settings: Settings = Depends(get_settings),
):
    result: DeleteCollectionWorkflowResult = await execute_durable_workflow(
        temporal_client,
        DeleteCollectionWorkflow.run,
        DeleteCollectionWorkflowInput(collection_name=collection_name),
        workflow_id=delete_collection_wf_id(collection_name),
        task_queue=settings.TEMPORAL_TASK_QUEUE,
    )
    return DeleteCollectionResponse(
        collection_name=result.collection_name,
        deleted=result.deleted,
    )
