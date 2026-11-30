from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from dtos.vdb_payload_dto import VDBChunkPayload
from services.chunking.chunking_service import ChunkingService
from services.lectures.lecture_exceptions import LectureConflictError
from services.lectures.lecture_service import LectureService
from temporal.client import EDUHUB_DATA_CONVERTER
from temporal.lecture import (
    DeleteLectureWorkflow,
    DeleteLectureWorkflowInput,
    LectureActivities,
    StoreLectureWorkflow,
    StoreLectureWorkflowInput,
)

_TEST_QUEUE = "test-lecture-queue"


def _build_lecture_activities(
    tmp_path: Path,
    *,
    lecture_exists: bool = False,
    add_lecture_exc: Exception | None = None,
    delete_vdb_exc: Exception | None = None,
):
    repo = MagicMock()
    existing_doc = (
        SimpleNamespace(
            lecture_id="lec_1",
            model_dump=lambda mode="json": {
                "lecture_id": "lec_1",
                "lecture_name": "Lecture 1",
                "course_id": "cs_1",
                "course_name": "CS",
                "content": "Full text",
                "summaries": {"0": "sum0"},
                "order": 1,
            },
        )
        if lecture_exists
        else None
    )
    repo.get_lecture_by_lecture_id = AsyncMock(return_value=existing_doc)
    repo.get_lectures_by_course = AsyncMock(return_value=[existing_doc] if existing_doc else [])
    repo.delete_by_lecture_id = AsyncMock(return_value=1 if existing_doc else 0)
    repo.delete_by_course_id = AsyncMock(return_value=1 if existing_doc else 0)
    repo.restore_lectures = AsyncMock(return_value=1)
    if add_lecture_exc is not None:
        repo.add_lecture = AsyncMock(side_effect=add_lecture_exc)
    else:
        repo.add_lecture = AsyncMock(return_value="mongo_id_1")

    poller = MagicMock()
    poller.done = MagicMock(return_value=True)
    poller.result = MagicMock(
        return_value=SimpleNamespace(content="Parsed lecture content text", sections=[], paragraphs=[])
    )
    doc_client = MagicMock()
    doc_client.begin_analyze_document = MagicMock(return_value=poller)

    vdb_service = MagicMock()
    vdb_service.store_batch = AsyncMock(return_value=True)
    if delete_vdb_exc is not None:
        vdb_service.delete_by_filter = AsyncMock(side_effect=delete_vdb_exc)
    else:
        vdb_service.delete_by_filter = AsyncMock(return_value={"deleted": True})

    lecture_service = LectureService(
        lecture_repo=repo,
        doc_intelligence_client=doc_client,
        vdb_service=vdb_service,
    )

    chunking_service = MagicMock(spec=ChunkingService)
    chunking_service.process_azure_analyze_result = AsyncMock(
        return_value=[
            VDBChunkPayload(
                text="Chunk 1 text",
                metadata={"chunk_id": "c1", "lecture_id": "lec_1", "course_id": "cs_1"},
            )
        ]
    )

    embedding_service = MagicMock()
    embedding_service.embed_chunks = AsyncMock(
        return_value=(["Chunk 1 text"], [[0.1, 0.2]], ["c1"], [{"lecture_id": "lec_1"}])
    )

    summarize_service = MagicMock()
    summarize_service.generate_all_summaries = AsyncMock(
        return_value={"0": "short", "1": "medium", "2": "detailed"}
    )

    acts = LectureActivities(
        lecture_service=lecture_service,
        chunking_service=chunking_service,
        embedding_service=embedding_service,
        vdb_service=vdb_service,
        summarize_service=summarize_service,
        storage_path=str(tmp_path),
    )
    return acts, repo, doc_client, vdb_service


def _register_all(acts: LectureActivities):
    return [
        acts.check_lecture_not_exists,
        acts.parse_and_stage_lecture,
        acts.embed_and_index_vdb,
        acts.generate_lecture_summaries,
        acts.save_lecture_mongo,
        acts.rollback_qdrant_lecture,
        acts.cleanup_lecture_staging,
        acts.snapshot_and_delete_mongo_lectures,
        acts.delete_qdrant_lecture_vectors,
        acts.restore_mongo_lectures,
    ]


@pytest.mark.asyncio
async def test_store_lecture_workflow_happy_path_and_staging_cleanup(tmp_path):
    acts, repo, doc_client, vdb_service = _build_lecture_activities(tmp_path, lecture_exists=False)
    payload = StoreLectureWorkflowInput(
        url="https://example.com/lec.pdf",
        lecture_id="lec_1",
        lecture_name="Intro",
        course_id="cs_1",
        course_name="CS",
        order=1,
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[StoreLectureWorkflow],
            activities=_register_all(acts),
        ):
            handle = await env.client.start_workflow(
                StoreLectureWorkflow.run,
                payload,
                id="store-lecture-lec_1",
                task_queue=_TEST_QUEUE,
            )
            result = await handle.result()
            status = await handle.query(StoreLectureWorkflow.get_status)

    assert result.status == "success"
    assert result.chunks_count == 1
    assert result.summary_levels == ["0", "1", "2"]
    assert status.status == "completed"
    assert status.vdb_indexed is True
    vdb_service.store_batch.assert_awaited_once()
    repo.add_lecture.assert_awaited_once()
    assert list((tmp_path / "staging").glob("*.json")) == []


@pytest.mark.asyncio
async def test_store_lecture_step0_duplicate_prevents_ocr_and_llm_spend(tmp_path):
    acts, _, doc_client, _ = _build_lecture_activities(tmp_path, lecture_exists=True)
    payload = StoreLectureWorkflowInput(
        url="https://example.com/lec.pdf",
        lecture_id="lec_1",
        lecture_name="Intro",
        course_id="cs_1",
        course_name="CS",
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[StoreLectureWorkflow],
            activities=_register_all(acts),
        ):
            with pytest.raises(WorkflowFailureError):
                await env.client.execute_workflow(
                    StoreLectureWorkflow.run,
                    payload,
                    id="store-lecture-dup",
                    task_queue=_TEST_QUEUE,
                )

    doc_client.begin_analyze_document.assert_not_called()


@pytest.mark.asyncio
async def test_store_lecture_mongo_conflict_triggers_qdrant_saga_rollback(tmp_path):
    acts, _, _, vdb_service = _build_lecture_activities(
        tmp_path,
        lecture_exists=False,
        add_lecture_exc=LectureConflictError(details={"lecture_id": "lec_1"}),
    )
    payload = StoreLectureWorkflowInput(
        url="https://example.com/lec.pdf",
        lecture_id="lec_1",
        lecture_name="Intro",
        course_id="cs_1",
        course_name="CS",
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[StoreLectureWorkflow],
            activities=_register_all(acts),
        ):
            handle = await env.client.start_workflow(
                StoreLectureWorkflow.run,
                payload,
                id="store-lecture-saga",
                task_queue=_TEST_QUEUE,
            )
            with pytest.raises(WorkflowFailureError):
                await handle.result()
            status = await handle.query(StoreLectureWorkflow.get_status)

    assert status.status == "rolled_back"
    assert status.vdb_indexed is False
    vdb_service.store_batch.assert_awaited_once()
    vdb_service.delete_by_filter.assert_awaited_once()
    assert list((tmp_path / "staging").glob("*.json")) == []


@pytest.mark.asyncio
async def test_delete_lecture_workflow_restores_mongo_when_qdrant_fails_permanently(tmp_path):
    acts, repo, _, _ = _build_lecture_activities(
        tmp_path,
        lecture_exists=True,
        delete_vdb_exc=RuntimeError("Qdrant permanent failure"),
    )
    # Force quick test by making VDB delete fail via non-retryable or normal retries (time-skipping!)
    # Override to verify restore_mongo_lectures executes after retries exhaust
    acts.delete_qdrant_lecture_vectors = AsyncMock(
        side_effect=acts.delete_qdrant_lecture_vectors
    )

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=EDUHUB_DATA_CONVERTER
    ) as env:
        # Fail fast after retries exhaust in time-skipping env
        from temporalio import activity
        from temporalio.exceptions import ApplicationError

        @activity.defn(name="delete_qdrant_lecture_vectors")
        async def failing_vdb_delete(input_dto: DeleteLectureWorkflowInput) -> None:
            raise ApplicationError("Qdrant dead", non_retryable=True)

        async with Worker(
            env.client,
            task_queue=_TEST_QUEUE,
            workflows=[DeleteLectureWorkflow],
            activities=[
                acts.snapshot_and_delete_mongo_lectures,
                failing_vdb_delete,
                acts.restore_mongo_lectures,
                acts.cleanup_lecture_staging,
            ],
        ):
            with pytest.raises(WorkflowFailureError):
                await env.client.execute_workflow(
                    DeleteLectureWorkflow.run,
                    DeleteLectureWorkflowInput(scope="lecture", target_id="lec_1"),
                    id="delete-lecture-saga",
                    task_queue=_TEST_QUEUE,
                )

    repo.delete_by_lecture_id.assert_awaited_once_with("lec_1")
    repo.restore_lectures.assert_awaited_once()
    assert list((tmp_path / "staging").glob("*.json")) == []
