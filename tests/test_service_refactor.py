import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from core.settings import Settings
from dtos.redis_session_dto import RedisSessionDTO
from integrations.vector_db.providers.bm25 import BM25Encoder
from integrations.vector_db.providers.qdrant_provider import QdrantDBProvider
from models import AnswerModel, LectureModel
from schemas import (
    BatchGradingRequest,
    DeleteLectureByIdRequest,
    DeleteLectureBycourseIdRequest,
    GradingRequest,
    SessionRequest,
)
from services.chatbot.agents.rag.retrieving.sql.sql_server_calling import SqlServerCalling
from services.chatbot.agents.rag.retrieving.vdb.reranker import Reranker
from services.chunking.chunking_service import ChunkingService
from services.grading.grading_exceptions import ReferenceAnswerNotFoundError
from services.grading.set_score import SetScoreService
from services.lectures.lecture_exceptions import LectureServiceException
from services.lectures.lecture_service import LectureService
from services.session.session_exceptions import SessionNotFoundError, SessionProcessingError
from services.session.session_service import SessionService


def _simple_tokens(text: str) -> list[str]:
    return [t for t in text.lower().split() if t.isalpha()]


@pytest.mark.asyncio
async def test_lecture_prepare_content_polls_and_heartbeats():
    poller = MagicMock()
    poller.done = MagicMock(side_effect=[False, False, True])
    expected_result = SimpleNamespace(content="# Parsed", sections=[], paragraphs=[])
    poller.result = MagicMock(return_value=expected_result)

    doc_client = MagicMock()
    doc_client.begin_analyze_document = MagicMock(return_value=poller)

    service = LectureService(
        lecture_repo=MagicMock(),
        doc_intelligence_client=doc_client,
        vdb_service=MagicMock(),
    )

    heartbeats = []
    res = await service.prepare_lecture_content(
        "https://example.com/lec.pdf",
        heartbeat_callback=lambda: heartbeats.append(1),
        poll_interval_seconds=0.01,
    )

    assert res is expected_result
    assert len(heartbeats) == 2
    assert poller.done.call_count == 3


@pytest.mark.asyncio
async def test_lecture_delete_restores_mongo_when_vdb_fails():
    lecture = LectureModel(
        lecture_id="lec_1",
        lecture_name="Intro",
        course_id="cs_101",
        course_name="CS",
        content="body",
        summaries={"0": "s0"},
    )
    repo = MagicMock()
    repo.get_lecture_by_lecture_id = AsyncMock(return_value=lecture)
    repo.delete_by_lecture_id = AsyncMock(return_value=1)
    repo.restore_lectures = AsyncMock(return_value=1)

    vdb_service = MagicMock()
    vdb_service.delete_by_filter = AsyncMock(side_effect=RuntimeError("Qdrant down"))

    service = LectureService(
        lecture_repo=repo,
        doc_intelligence_client=MagicMock(),
        vdb_service=vdb_service,
    )

    with pytest.raises(LectureServiceException):
        await service.delete_lecture(DeleteLectureByIdRequest(lecture_id="lec_1"))

    repo.delete_by_lecture_id.assert_awaited_once_with("lec_1")
    repo.restore_lectures.assert_awaited_once()
    restored_models = repo.restore_lectures.call_args.args[0]
    assert len(restored_models) == 1
    assert restored_models[0].lecture_id == "lec_1"


@pytest.mark.asyncio
async def test_course_delete_handles_multiple_lectures():
    lectures = [
        LectureModel(lecture_id="l1", lecture_name="L1", course_id="c1", course_name="C", content="a"),
        LectureModel(lecture_id="l2", lecture_name="L2", course_id="c1", course_name="C", content="b"),
    ]
    repo = MagicMock()
    repo.get_lectures_by_course = AsyncMock(return_value=lectures)
    repo.delete_by_course_id = AsyncMock(return_value=2)

    vdb_service = MagicMock()
    vdb_service.delete_by_filter = AsyncMock(return_value={"deleted": True})

    service = LectureService(
        lecture_repo=repo,
        doc_intelligence_client=MagicMock(),
        vdb_service=vdb_service,
    )

    res = await service.delete_lectures_by_course(DeleteLectureBycourseIdRequest(course_id="c1"))
    assert res.deleted_count == 2
    vdb_service.delete_by_filter.assert_awaited_once()


@pytest.mark.asyncio
async def test_chunking_deterministic_uuid5_and_empty_sections_regression():
    chunker = ChunkingService()
    para_text = " ".join(["machine learning algorithm optimization example"] * 3)
    analyze_result = {
        "content": para_text,
        "sections": [],
        "paragraphs": [
            {"text": para_text, "bounding_regions": [{"page_number": 1}]},
        ],
    }

    first = await chunker.process_azure_analyze_result(
        prepared_content=analyze_result,
        lecture_id="lec_99",
        course_id="cs_9",
        lecture_name="ML",
        course_name="AI",
    )
    second = await chunker.process_azure_analyze_result(
        prepared_content=analyze_result,
        lecture_id="lec_99",
        course_id="cs_9",
        lecture_name="ML",
        course_name="AI",
    )

    assert len(first) == 1
    assert first[0].metadata["chunk_id"] == second[0].metadata["chunk_id"]


@pytest.mark.asyncio
async def test_session_end_does_not_clear_redis_if_persona_save_fails():
    dto = RedisSessionDTO(
        user_id="u1",
        messages=[{"role": "user", "content": "hi"}],
        persona="Visual learner",
        summary=None,
    )
    redis_provider = MagicMock()
    redis_provider.get_collection = AsyncMock(return_value=dto)
    redis_provider.clear_session_collection = AsyncMock()

    embedding_service = MagicMock()
    embedding_service.embed_chunks = AsyncMock(return_value=(["sum"], [[0.1, 0.2]], ["id1"], [{"user_id": "u1"}]))

    vdb_service = MagicMock()
    vdb_service.store_batch = AsyncMock(return_value=True)

    persona_repo = MagicMock()
    persona_repo.upsert_persona = AsyncMock(side_effect=RuntimeError("Mongo down"))

    summary_chain = MagicMock()
    summary_chain.ainvoke = AsyncMock(return_value="Generated session summary")

    service = SessionService(
        redis_provider=redis_provider,
        embedding_service=embedding_service,
        vdb_service=vdb_service,
        student_persona_repo=persona_repo,
        summary_chain=summary_chain,
    )

    with pytest.raises(SessionProcessingError):
        await service.end_session(SessionRequest(user_id="u1", session_id="s1"))

    summary_chain.ainvoke.assert_awaited_once()
    vdb_service.store_batch.assert_awaited_once()
    redis_provider.clear_session_collection.assert_not_awaited()


@pytest.mark.asyncio
async def test_session_delete_validation_shared_for_single_and_all_user_sessions():
    redis_provider = MagicMock()
    redis_provider.is_session_active = AsyncMock(return_value=True)
    redis_provider.has_active_sessions = AsyncMock(return_value=False)

    vdb_client = MagicMock()
    vdb_client.is_collection_existed = AsyncMock(return_value=True)
    vdb_client.get_collection_chunks = AsyncMock(return_value={"chunks": []})
    vdb_service = MagicMock(vdb_client=vdb_client)

    service = SessionService(
        redis_provider=redis_provider,
        embedding_service=MagicMock(),
        vdb_service=vdb_service,
        student_persona_repo=MagicMock(),
    )

    with pytest.raises(SessionProcessingError):
        await service.delete_session("u1", "s1")

    with pytest.raises(SessionNotFoundError):
        await service.delete_user_sessions("u1")


@pytest.mark.asyncio
async def test_set_score_preserves_reference_not_found_and_deduplicates_lookups():
    answer_repo = MagicMock()
    answer_repo.get_answer = AsyncMock(return_value=None)

    lc_client = MagicMock()
    lc_client.get_langchain_llm = MagicMock(return_value=MagicMock())

    with patch("services.grading.set_score.build_requery_chain", return_value=MagicMock()):
        scorer = SetScoreService(
            answer_repo=answer_repo,
            settings=Settings(),
            lc_openai_client=lc_client,
        )

    with pytest.raises(ReferenceAnswerNotFoundError):
        await scorer.batch_grade(
            BatchGradingRequest(
                items=[GradingRequest(question_id="missing_q", answer="ans")]
            )
        )

    # Deduplication test
    answer_repo.get_answer = AsyncMock(
        return_value=AnswerModel(question="Q1", text="Reference answer", word_count=2)
    )
    refs = await scorer.fetch_references(["q1", "q1", "q1"])
    assert list(refs.keys()) == ["q1"]
    assert answer_repo.get_answer.await_count == 1


def test_bm25_fit_append_preserves_vocab_ids_and_serializes():
    enc = BM25Encoder(tokenizer=_simple_tokens)
    enc.fit(["alpha beta gamma", "alpha delta"])
    old_vocab = dict(enc.vocab)

    enc.fit_append(["beta epsilon zeta"])
    for term, idx in old_vocab.items():
        assert enc.vocab[term] == idx
    assert "epsilon" in enc.vocab
    assert enc.doc_count == 3

    restored = BM25Encoder.from_dict(enc.to_dict(), tokenizer=_simple_tokens)
    assert restored.vocab == enc.vocab
    assert restored.df == enc.df
    idx1, vals1 = enc.encode("alpha epsilon")
    idx2, vals2 = restored.encode("alpha epsilon")
    assert idx1 == idx2
    assert vals1 == pytest.approx(vals2)


@pytest.mark.asyncio
async def test_qdrant_provider_reloads_shared_bm25_snapshot_when_updated_on_disk(tmp_path):
    worker_provider = QdrantDBProvider(
        url="http://localhost:6333",
        distance_method="cosine",
        vector_size=3,
        storage_path=str(tmp_path),
    )
    api_provider = QdrantDBProvider(
        url="http://localhost:6333",
        distance_method="cosine",
        vector_size=3,
        storage_path=str(tmp_path),
    )

    bm25_v1 = BM25Encoder(tokenizer=_simple_tokens)
    bm25_v1.fit(["neural networks lecture"])
    worker_provider._save_bm25_snapshot("lectures", bm25_v1)

    loaded_1 = api_provider._load_bm25_if_newer("lectures")
    assert loaded_1 is not None
    assert "neural" in loaded_1.vocab
    assert "quantum" not in loaded_1.vocab

    # Worker ingests second lecture and updates snapshot
    bm25_v2 = BM25Encoder.from_dict(bm25_v1.to_dict(), tokenizer=_simple_tokens)
    bm25_v2.fit_append(["quantum computing lecture"])
    # Ensure mtime_ns ticks forward deterministically on fast filesystems
    worker_provider._save_bm25_snapshot("lectures", bm25_v2)
    snap_path = worker_provider._bm25_file_path("lectures")
    assert snap_path is not None and snap_path.exists()
    data = json.loads(snap_path.read_text(encoding="utf-8"))
    assert "quantum" in data["vocab"]

    # Force newer mtime_ns to simulate cross-process write tick
    import os
    old_mtime = api_provider._bm25_mtime["lectures"]
    os.utime(snap_path, ns=(old_mtime + 1_000_000, old_mtime + 1_000_000))

    loaded_2 = api_provider._load_bm25_if_newer("lectures")
    assert loaded_2 is not None
    assert "quantum" in loaded_2.vocab


@pytest.mark.asyncio
async def test_sql_server_calling_tenacity_retries_transient_and_fails_fast_on_404():
    caller = SqlServerCalling(base_url="http://example.test", timeout=2.0)

    req = httpx.Request("GET", "http://example.test/get_student_courses.php")
    resp_503 = httpx.Response(503, request=req)
    resp_200 = httpx.Response(200, request=req, json={"data": [{"course_id": "CS101", "name": "CS"}]})
    resp_404 = httpx.Response(404, request=req)

    # Mock asyncio.sleep inside tenacity to avoid test delay
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.side_effect = [
            httpx.ReadTimeout("timeout", request=req),
            resp_503,
            resp_200,
        ]
        courses = await caller.get_student_courses("stu_1")
        assert len(courses) == 1
        assert mock_get.await_count == 3

        mock_get.reset_mock()
        mock_get.side_effect = [resp_404]
        with pytest.raises(httpx.HTTPStatusError):
            await caller.get_student_courses("stu_1")
        assert mock_get.await_count == 1


@pytest.mark.asyncio
async def test_reranker_tenacity_retries_transient_429_and_fails_fast_on_401():
    reranker = Reranker(api_key="test-key")
    docs = [{"id": "1", "text": "hello", "score": 0.9, "metadata": {}}]

    rate_limit_exc = Exception("rate limit")
    rate_limit_exc.status_code = 429

    unauthorized_exc = Exception("unauthorized")
    unauthorized_exc.status_code = 401

    rerank_response = SimpleNamespace(results=[SimpleNamespace(index=0, relevance_score=0.95)])

    reranker.client.rerank = AsyncMock(side_effect=[rate_limit_exc, rerank_response])
    res = await reranker.rerank("hello", docs, top_k=1)
    assert len(res) == 1
    assert res[0]["rerank_score"] == 0.95
    assert reranker.client.rerank.await_count == 2

    reranker.client.rerank = AsyncMock(side_effect=[unauthorized_exc])
    with pytest.raises(Exception, match="unauthorized"):
        await reranker.rerank("hello", docs, top_k=1)
    assert reranker.client.rerank.await_count == 1
