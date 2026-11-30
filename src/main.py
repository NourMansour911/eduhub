from contextlib import asynccontextmanager
import os
import uvicorn

from core import get_settings

settings = get_settings()
os.environ["LANGCHAIN_TRACING_V2"] = "true"
os.environ["LANGCHAIN_API_KEY"] = settings.LANGSMITH_API_KEY
os.environ["LANGCHAIN_PROJECT"] = settings.APP_NAME

if "SSL_CERT_FILE" in os.environ and not os.path.exists(os.environ["SSL_CERT_FILE"]):
    del os.environ["SSL_CERT_FILE"]

from fastapi import FastAPI
from core import app_exception_handler
from core.app_exceptions import AppException
from core.container import build_container, close_container
from helpers.logger import get_logger
from routers import (
    assistant_router,
    grading_router,
    home_router,
    lecture_router,
    session_router,
    tasks_router,
    user_router,
    vectordb_router,
)

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.add_exception_handler(AppException, app_exception_handler)

    container = await build_container(settings, include_chatbot=True, connect_temporal=True)
    app.state.container = container
    app.state.vdb_client = container.vdb_client
    app.state.embedding_client = container.embedding_client
    app.state.langchain_client = container.langchain_client
    app.state.prompt_registry = container.prompt_registry
    app.state.mongo_client = container.mongo_client
    app.state.mongo_db = container.mongo_db
    app.state.answer_repo = container.answer_repo
    app.state.lecture_repo = container.lecture_repo
    app.state.evaluation_repo = container.evaluation_repo
    app.state.student_persona_repo = container.student_persona_repo
    app.state.student_artifact_repo = container.student_artifact_repo
    app.state.redis_provider = container.redis_provider
    app.state.doc_intelligence_client = container.doc_intelligence_client
    app.state.vdb_service = container.vdb_service
    app.state.embedding_service = container.embedding_service
    app.state.lecture_service = container.lecture_service
    app.state.summarize_service = container.summarize_service
    app.state.litellm_admin = container.litellm_admin
    app.state.rate_limiter = container.rate_limiter
    app.state.summary_chain = container.summary_chain
    app.state.persona_chain = container.persona_chain
    app.state.session_service = container.session_service
    app.state.set_reference_service = container.set_reference_service
    app.state.set_score_service = container.set_score_service
    app.state.task_dispatch_service = container.task_dispatch_service
    app.state.guardrail_pipeline = container.guardrail_pipeline
    app.state.chatbot_service = container.chatbot_service
    app.state.temporal_client = container.temporal_client

    yield
    await close_container(container)


app = FastAPI(lifespan=lifespan)
app.add_exception_handler(AppException, app_exception_handler)
app.include_router(home_router.home_route)
app.include_router(grading_router.grading_route)
app.include_router(lecture_router.lecture_route)
app.include_router(session_router.session_route)
app.include_router(vectordb_router.vectordb_route)
app.include_router(assistant_router.assistant_route)
app.include_router(user_router.user_route)
app.include_router(tasks_router.tasks_route)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    uvicorn.run("main:app", host="0.0.0.0", port=81, reload=True)
