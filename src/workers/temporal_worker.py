import asyncio
import os
from typing import Any, Callable, List, Tuple

from core import get_settings

settings = get_settings()
os.environ["LANGCHAIN_TRACING_V2"] = "true"
os.environ["LANGCHAIN_API_KEY"] = settings.LANGSMITH_API_KEY
os.environ["LANGCHAIN_PROJECT"] = settings.APP_NAME

if "SSL_CERT_FILE" in os.environ and not os.path.exists(os.environ["SSL_CERT_FILE"]):
    del os.environ["SSL_CERT_FILE"]

from temporalio.worker import Worker

from core.container import ServiceContainer, build_container, close_container
from helpers.logger import configure_temporal_logging, get_logger
from temporal.chatbot_bg import ChatbotBGActivities, PersonaSummaryUpdateWorkflow
from temporal.evaluation import EvalActivities, RAGEvalWorkflow
from temporal.grading import BatchGradingWorkflow, GradingActivities
from temporal.lecture import DeleteLectureWorkflow, LectureActivities, StoreLectureWorkflow
from temporal.schedules import ensure_rag_eval_schedule
from temporal.session import (
    DeleteCollectionWorkflow,
    DeleteSessionDataWorkflow,
    EndSessionWorkflow,
    SessionActivities,
)
from temporal.student_tasks import (
    CourseQuizWorkflow,
    CourseStudyPlanWorkflow,
    StudentWorkflowActivities,
    WeaknessRemediationWorkflow,
)

logger = get_logger(__name__)


def build_worker_registrations(
    container: ServiceContainer,
) -> Tuple[List[Any], List[Callable[..., Any]]]:
    lecture_activities = LectureActivities(
        lecture_service=container.lecture_service,
        chunking_service=container.chunking_service,
        embedding_service=container.embedding_service,
        vdb_service=container.vdb_service,
        summarize_service=container.summarize_service,
        storage_path=container.settings.STORAGE_PATH,
    )
    session_activities = SessionActivities(
        session_service=container.session_service,
        vdb_service=container.vdb_service,
    )
    grading_activities = GradingActivities(
        set_score_service=container.set_score_service,
    )
    chatbot_bg_activities = ChatbotBGActivities(
        redis_provider=container.redis_provider,
        summary_chain=container.summary_chain,
        persona_chain=container.persona_chain,
    )
    eval_activities = EvalActivities(
        evaluation_repo=container.evaluation_repo,
        eval_llm=container.eval_llm,
        judge_model_name=container.settings.get_model_for("eval"),
    )
    student_activities = StudentWorkflowActivities(
        study_service=container.student_study_service,
    )

    workflows: List[Any] = [
        StoreLectureWorkflow,
        DeleteLectureWorkflow,
        EndSessionWorkflow,
        DeleteSessionDataWorkflow,
        DeleteCollectionWorkflow,
        BatchGradingWorkflow,
        PersonaSummaryUpdateWorkflow,
        RAGEvalWorkflow,
        CourseStudyPlanWorkflow,
        CourseQuizWorkflow,
        WeaknessRemediationWorkflow,
    ]
    activities: List[Callable[..., Any]] = [
        lecture_activities.check_lecture_not_exists,
        lecture_activities.parse_and_stage_lecture,
        lecture_activities.embed_and_index_vdb,
        lecture_activities.generate_lecture_summaries,
        lecture_activities.save_lecture_mongo,
        lecture_activities.rollback_qdrant_lecture,
        lecture_activities.cleanup_lecture_staging,
        lecture_activities.snapshot_and_delete_mongo_lectures,
        lecture_activities.delete_qdrant_lecture_vectors,
        lecture_activities.restore_mongo_lectures,
        session_activities.prepare_session_archive,
        session_activities.archive_session_vectors,
        session_activities.save_student_persona,
        session_activities.clear_redis_session,
        session_activities.validate_and_delete_vdb_sessions,
        session_activities.delete_student_persona_mongo,
        session_activities.delete_vdb_collection,
        grading_activities.load_grading_references,
        grading_activities.grade_sub_batch,
        chatbot_bg_activities.update_persona_and_summary,
        eval_activities.fetch_unevaluated_eval_ids,
        eval_activities.evaluate_single_rag_session,
        student_activities.mark_artifact_running,
        student_activities.mark_artifact_failed,
        student_activities.load_course_syllabus,
        student_activities.load_student_persona,
        student_activities.load_student_profile_and_history,
        student_activities.condense_lecture_for_study_plan,
        student_activities.synthesize_and_save_study_plan,
        student_activities.generate_lecture_quiz_items,
        student_activities.curate_and_save_quiz,
        student_activities.diagnose_student_gaps,
        student_activities.retrieve_remediation_context,
        student_activities.synthesize_and_save_remediation_guide,
        student_activities.notify_active_session_if_present,
    ]
    return workflows, activities


async def main() -> None:
    configure_temporal_logging()
    container = await build_container(settings, include_chatbot=False, connect_temporal=True)
    if container.temporal_client is None:
        raise RuntimeError("Temporal client failed to initialize in temporal_worker.")

    await ensure_rag_eval_schedule(
        container.temporal_client,
        settings.TEMPORAL_TASK_QUEUE,
    )

    workflows, activities = build_worker_registrations(container)
    worker = Worker(
        container.temporal_client,
        task_queue=settings.TEMPORAL_TASK_QUEUE,
        workflows=workflows,
        activities=activities,
    )

    logger.info(
        "Temporal Worker listening on queue='%s' (%d workflows, %d activities).",
        settings.TEMPORAL_TASK_QUEUE,
        len(workflows),
        len(activities),
    )
    try:
        await worker.run()
    finally:
        await close_container(container)


if __name__ == "__main__":
    asyncio.run(main())
