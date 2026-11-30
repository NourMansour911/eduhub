from dataclasses import dataclass
from typing import Any, Optional

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable
from langchain_openai import ChatOpenAI
from motor.motor_asyncio import AsyncIOMotorClient
from temporalio.client import Client

from core.settings import Settings
from helpers.logger import get_logger
from integrations.litellm_admin import LiteLLMAdminClient
from integrations.llm import LCOpenAI, LLMFactory, PromptRegistry
from integrations.redis_provider import RedisProvider
from integrations.vector_db import VectorDBFactory
from repositories.answer_repo import AnswerRepo
from repositories.evaluation_repo import EvaluationRepo
from repositories.lecture_repo import LectureRepo
from repositories.mongo_bootstrap import init_mongo_resources
from repositories.student_artifact_repo import StudentArtifactRepo
from repositories.student_persona_repo import StudentPersonaRepo
from services.chatbot.agents.rag.nodes.planner import PlannerNode
from services.chatbot.agents.rag.nodes.reflection import ReflectionNode
from services.chatbot.agents.rag.retrieving.sql.sql_server_calling import SqlServerCalling
from services.chatbot.agents.rag.retrieving.vdb.search_service import SearchService
from services.chatbot.chains.persona_chain import PROMPT as PERSONA_PROMPT, build_persona_chain
from services.chatbot.chains.summary_chain import PROMPT as SUMMARY_PROMPT, build_summary_chain
from services.chatbot.chatbot_service import ChatbotService
from services.chatbot.nodes.answering_node import AnsweringNode
from services.chatbot.nodes.orchestrator_node import OrchestratorNode
from services.chatbot.rate_limiter import UserRateLimiter
from services.chatbot.security.guardrail_pipeline import GuardrailPipeline
from services.chunking.chunking_service import ChunkingService
from services.embedding.embedding_service import ChunkEmbeddingService
from services.grading.grading_chain import GRADING_PROMPT
from services.grading.set_reference import SetReferenceService
from services.grading.set_score import SetScoreService
from services.lectures.lecture_service import LectureService
from services.session.session_service import SessionService
from services.summarize.summarize_chain import (
    SUMMARIZE_LEVEL0_PROMPT,
    SUMMARIZE_LEVEL1_PROMPT,
    SUMMARIZE_LEVEL2_PROMPT,
)
from services.summarize.summarize_service import SummarizeService
from services.tasks.chains import (
    GAP_DIAGNOSIS_PROMPT,
    QUIZ_MAP_PROMPT,
    QUIZ_REDUCE_PROMPT,
    REMEDIATION_GUIDE_PROMPT,
    STUDY_PLAN_MAP_PROMPT,
    STUDY_PLAN_REDUCE_PROMPT,
)
from services.tasks.student_study_service import StudentStudyService
from services.tasks.task_dispatch_service import TaskDispatchService
from services.vdb_service.vectordb_service import VDBService
from temporal.client import create_temporal_client

logger = get_logger(__name__)


@dataclass
class ServiceContainer:
    settings: Settings
    vdb_client: Any
    embedding_client: Any
    langchain_client: LCOpenAI
    prompt_registry: PromptRegistry
    mongo_client: AsyncIOMotorClient
    mongo_db: Any
    answer_repo: AnswerRepo
    lecture_repo: LectureRepo
    evaluation_repo: EvaluationRepo
    student_persona_repo: StudentPersonaRepo
    student_artifact_repo: StudentArtifactRepo
    redis_provider: RedisProvider
    doc_intelligence_client: DocumentIntelligenceClient
    vdb_service: VDBService
    chunking_service: ChunkingService
    embedding_service: ChunkEmbeddingService
    lecture_service: LectureService
    summarize_service: SummarizeService
    litellm_admin: LiteLLMAdminClient
    rate_limiter: UserRateLimiter
    summary_chain: Runnable
    persona_chain: Runnable
    session_service: SessionService
    set_reference_service: SetReferenceService
    set_score_service: SetScoreService
    eval_llm: ChatOpenAI
    sql_server_calling: SqlServerCalling
    student_study_service: StudentStudyService
    task_dispatch_service: TaskDispatchService
    guardrail_pipeline: Optional[GuardrailPipeline]
    chatbot_service: Optional[ChatbotService]
    temporal_client: Optional[Client]


def _build_prompt_fallbacks() -> dict[str, ChatPromptTemplate]:
    return {
        "orchestrator": ChatPromptTemplate.from_messages([
            ("system", OrchestratorNode.SYSTEM_MSG),
            ("human", OrchestratorNode.CONTEXT_MSG),
        ]),
        "planner": ChatPromptTemplate.from_messages([
            ("system", PlannerNode.SYSTEM_MSG),
            ("human", PlannerNode.CONTEXT_MSG),
        ]),
        "reflection": ChatPromptTemplate.from_messages([
            ("system", ReflectionNode.SYSTEM_MSG),
            ("human", ReflectionNode.CONTEXT_MSG),
        ]),
        "answering": ChatPromptTemplate.from_messages([
            ("system", AnsweringNode.SYSTEM_MSG),
            ("human", AnsweringNode.CONTEXT_MSG),
        ]),
        "grading": GRADING_PROMPT,
        "summarize-level0": SUMMARIZE_LEVEL0_PROMPT,
        "summarize-level1": SUMMARIZE_LEVEL1_PROMPT,
        "summarize-level2": SUMMARIZE_LEVEL2_PROMPT,
        "session-summary": SUMMARY_PROMPT,
        "persona": PERSONA_PROMPT,
        "study-plan-map": STUDY_PLAN_MAP_PROMPT,
        "study-plan-reduce": STUDY_PLAN_REDUCE_PROMPT,
        "quiz-map": QUIZ_MAP_PROMPT,
        "quiz-reduce": QUIZ_REDUCE_PROMPT,
        "gap-diagnosis": GAP_DIAGNOSIS_PROMPT,
        "remediation-guide": REMEDIATION_GUIDE_PROMPT,
    }


async def build_container(
    settings: Settings,
    *,
    include_chatbot: bool = True,
    connect_temporal: bool = True,
) -> ServiceContainer:
    vdb_factory = VectorDBFactory(settings)
    vdb_client = vdb_factory.create(provider=settings.VECTOR_DB_BACKEND)
    vdb_client.connect()
    collections = await vdb_client.list_all_collections()
    logger.info("VectorDB client loaded successfully. Collections: %s", collections)

    llm_factory = LLMFactory()
    embedding_client = llm_factory.create(api_key="hf", provider=settings.EMBEDDING_BACKEND)
    embedding_client.set_embedding_model(
        model_id=settings.EMBEDDING_MODEL_ID,
        embedding_size=settings.EMBEDDING_MODEL_SIZE,
    )
    logger.info("Embedding client loaded successfully")

    langchain_client = LCOpenAI(
        api_key=settings.OPENAI_API_KEY,
        api_url=settings.OPENAI_API_URL,
    )
    logger.info("LangChain client loaded successfully")

    prompt_registry = PromptRegistry(settings=settings, fallbacks=_build_prompt_fallbacks())
    await prompt_registry.initialize()
    logger.info("Prompt registry initialized successfully")

    mongo_client = AsyncIOMotorClient(settings.MONGODB_URL)
    mongo_db = mongo_client[settings.MONGO_DB_NAME]
    mongo_repos = await init_mongo_resources(
        mongo_db,
        [AnswerRepo, LectureRepo, EvaluationRepo, StudentPersonaRepo, StudentArtifactRepo],
    )
    answer_repo = mongo_repos["AnswerRepo"]
    lecture_repo = mongo_repos["LectureRepo"]
    evaluation_repo = mongo_repos["EvaluationRepo"]
    student_persona_repo = mongo_repos["StudentPersonaRepo"]
    student_artifact_repo = mongo_repos["StudentArtifactRepo"]
    logger.info("Mongo repositories loaded successfully")

    redis_provider = RedisProvider(settings.REDIS_URL)
    await redis_provider.connect()
    logger.info("Redis provider loaded successfully")

    doc_intelligence_client = DocumentIntelligenceClient(
        endpoint=settings.AZURE_DOC_ENDPOINT,
        credential=AzureKeyCredential(settings.AZURE_DOC_KEY),
    )
    logger.info("Azure Document Intelligence client loaded successfully")

    vdb_service = VDBService(vdb_client=vdb_client)
    chunking_service = ChunkingService()
    embedding_service = ChunkEmbeddingService(embedding_client=embedding_client)

    # Temporal-executed LLMs use max_retries=0 so Temporal owns retry scheduling cleanly
    summary_llm = langchain_client.get_langchain_llm(
        model=settings.get_model_for("summary"),
        temperature=0.1,
        top_p=0.85,
        max_retries=0,
    )
    lecture_service = LectureService(
        lecture_repo=lecture_repo,
        doc_intelligence_client=doc_intelligence_client,
        vdb_service=vdb_service,
    )
    summarize_service = SummarizeService(
        lecture_repo=lecture_repo,
        summary_llm=summary_llm,
        prompts={
            0: prompt_registry.get("summarize-level0"),
            1: prompt_registry.get("summarize-level1"),
            2: prompt_registry.get("summarize-level2"),
        },
    )

    litellm_admin = LiteLLMAdminClient(
        base_url=settings.LITELLM_ADMIN_URL,
        master_key=settings.get_litellm_master_key(),
    )
    rate_limiter = UserRateLimiter(redis_provider=redis_provider)
    logger.info("LiteLLMAdminClient and UserRateLimiter initialized successfully")

    session_summary_llm = langchain_client.get_langchain_llm(
        model=settings.get_model_for("summary"),
        temperature=0.2,
        max_retries=0,
    )
    persona_llm = langchain_client.get_langchain_llm(
        model=settings.get_model_for("persona"),
        temperature=0.1,
        max_retries=0,
    )
    summary_chain = build_summary_chain(
        session_summary_llm,
        prompt=prompt_registry.get("session-summary"),
    )
    persona_chain = build_persona_chain(
        persona_llm,
        prompt=prompt_registry.get("persona"),
    )

    session_service = SessionService(
        redis_provider=redis_provider,
        embedding_service=embedding_service,
        vdb_service=vdb_service,
        student_persona_repo=student_persona_repo,
        litellm_admin=litellm_admin,
        summary_chain=summary_chain,
    )
    set_reference_service = SetReferenceService(answer_repo=answer_repo)
    set_score_service = SetScoreService(
        answer_repo=answer_repo,
        settings=settings,
        lc_openai_client=langchain_client,
        prompt=prompt_registry.get("grading"),
        max_retries=0,
    )
    eval_llm = langchain_client.get_langchain_llm(
        model=settings.get_model_for("eval"),
        temperature=0.0,
        max_retries=0,
    )

    temporal_client: Optional[Client] = None
    if connect_temporal:
        temporal_client = await create_temporal_client(settings)

    sql_server_calling = SqlServerCalling(base_url=settings.DB_BASE_URL)
    worker_search_service = SearchService(
        vdb_client=vdb_client,
        embedding_client=embedding_client,
        settings=settings,
        langchain_client=langchain_client,
        llm_max_retries=0,
    )
    student_study_service = StudentStudyService(
        sql_server_calling=sql_server_calling,
        lecture_repo=lecture_repo,
        summarize_service=summarize_service,
        student_persona_repo=student_persona_repo,
        evaluation_repo=evaluation_repo,
        search_service=worker_search_service,
        student_artifact_repo=student_artifact_repo,
        redis_provider=redis_provider,
        lc_openai_client=langchain_client,
        prompt_registry=prompt_registry,
        settings=settings,
    )
    task_dispatch_service = TaskDispatchService(
        temporal_client=temporal_client,
        student_artifact_repo=student_artifact_repo,
        sql_server_calling=sql_server_calling,
        redis_provider=redis_provider,
        litellm_admin=litellm_admin,
        settings=settings,
    )

    guardrail_pipeline: Optional[GuardrailPipeline] = None
    chatbot_service: Optional[ChatbotService] = None
    if include_chatbot:
        guardrail_pipeline = GuardrailPipeline(settings=settings)
        logger.info("GuardrailPipeline loaded successfully")
        chatbot_service = ChatbotService(
            lc_openai_client=langchain_client,
            settings=settings,
            vdb_client=vdb_client,
            embedding_client=embedding_client,
            lecture_service=lecture_service,
            summarize_service=summarize_service,
            redis_provider=redis_provider,
            evaluation_repo=evaluation_repo,
            student_persona_repo=student_persona_repo,
            prompt_registry=prompt_registry,
            guardrail_pipeline=guardrail_pipeline,
            rate_limiter=rate_limiter,
            litellm_admin=litellm_admin,
            summary_chain=summary_chain,
            persona_chain=persona_chain,
            temporal_client=temporal_client,
            temporal_task_queue=settings.TEMPORAL_TASK_QUEUE,
            task_dispatch_service=task_dispatch_service,
        )

    logger.info("ServiceContainer initialized successfully")
    return ServiceContainer(
        settings=settings,
        vdb_client=vdb_client,
        embedding_client=embedding_client,
        langchain_client=langchain_client,
        prompt_registry=prompt_registry,
        mongo_client=mongo_client,
        mongo_db=mongo_db,
        answer_repo=answer_repo,
        lecture_repo=lecture_repo,
        evaluation_repo=evaluation_repo,
        student_persona_repo=student_persona_repo,
        student_artifact_repo=student_artifact_repo,
        redis_provider=redis_provider,
        doc_intelligence_client=doc_intelligence_client,
        vdb_service=vdb_service,
        chunking_service=chunking_service,
        embedding_service=embedding_service,
        lecture_service=lecture_service,
        summarize_service=summarize_service,
        litellm_admin=litellm_admin,
        rate_limiter=rate_limiter,
        summary_chain=summary_chain,
        persona_chain=persona_chain,
        session_service=session_service,
        set_reference_service=set_reference_service,
        set_score_service=set_score_service,
        eval_llm=eval_llm,
        sql_server_calling=sql_server_calling,
        student_study_service=student_study_service,
        task_dispatch_service=task_dispatch_service,
        guardrail_pipeline=guardrail_pipeline,
        chatbot_service=chatbot_service,
        temporal_client=temporal_client,
    )


async def close_container(container: ServiceContainer) -> None:
    container.vdb_client.disconnect()
    await container.redis_provider.disconnect()
    container.mongo_client.close()
    logger.info("ServiceContainer connections closed.")
