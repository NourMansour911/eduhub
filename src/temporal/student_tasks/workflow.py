import asyncio
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from services.tasks.chains import GapDiagnosisOutput, LectureQuizChunkOutput, LectureStudySummary
    from temporal.constants import (
        EXTERNAL_FETCH_RETRY,
        FAST_DB_RETRY,
        HEAVY_LLM_RETRY,
        LLM_RETRY,
        MAX_CONCURRENT_LECTURE_ACTIVITIES,
        VDB_SEARCH_RETRY,
    )
    from .activities import StudentWorkflowActivities
    from .schemas import (
        CourseQuizWorkflowInput,
        LectureRefDTO,
        StudentHistorySnapshotDTO,
        StudyPlanWorkflowInput,
        SyllabusSnapshotDTO,
        WeaknessRemediationWorkflowInput,
        WorkflowArtifactOutputDTO,
        WorkflowProgressDTO,
    )


async def _mark_failed(workflow_id: str, exc: Exception) -> None:
    # Workflow exception propagation is logged automatically by Temporal; only log if cleanup fails
    try:
        await workflow.execute_activity_method(
            StudentWorkflowActivities.mark_artifact_failed,
            args=[workflow_id, str(exc)],
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=FAST_DB_RETRY,
        )
    except Exception as cleanup_exc:
        workflow.logger.warning(f"Failed marking artifact '{workflow_id}' failed: {cleanup_exc}")


async def _notify_session_if_present(student_id: str, session_id: Optional[str], note: str) -> None:
    if not session_id:
        return
    await workflow.execute_activity_method(
        StudentWorkflowActivities.notify_active_session_if_present,
        args=[student_id, session_id, note],
        start_to_close_timeout=timedelta(seconds=15),
        retry_policy=FAST_DB_RETRY,
    )


def _allocate_question_quotas(
    lectures: List[LectureRefDTO],
    num_questions: int,
) -> List[Tuple[LectureRefDTO, int]]:
    count = len(lectures)
    if count == 0 or num_questions <= 0:
        return []
    base_q, remainder = divmod(num_questions, count)
    allocations: List[Tuple[LectureRefDTO, int]] = []
    for idx, lec in enumerate(lectures):
        quota = base_q + (1 if idx < remainder else 0)
        if quota > 0:
            allocations.append((lec, quota))
    return allocations


@workflow.defn
class CourseStudyPlanWorkflow:
    def __init__(self) -> None:
        self._progress = WorkflowProgressDTO(stage="queued", message="Queued")

    @workflow.query
    def get_progress(self) -> WorkflowProgressDTO:
        return self._progress

    @workflow.run
    async def run(self, input_dto: StudyPlanWorkflowInput) -> WorkflowArtifactOutputDTO:
        try:
            self._progress = WorkflowProgressDTO(stage="running", message="Loading course syllabus and persona")
            workflow.logger.info(f"Starting CourseStudyPlanWorkflow for course='{input_dto.course_id}'")
            await workflow.execute_activity_method(
                StudentWorkflowActivities.mark_artifact_running,
                input_dto.workflow_id,
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=FAST_DB_RETRY,
            )

            syllabus, persona = await asyncio.gather(
                workflow.execute_activity_method(
                    StudentWorkflowActivities.load_course_syllabus,
                    args=[input_dto.course_id, None],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=EXTERNAL_FETCH_RETRY,
                ),
                workflow.execute_activity_method(
                    StudentWorkflowActivities.load_student_persona,
                    input_dto.student_id,
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=EXTERNAL_FETCH_RETRY,
                ),
            )

            total_lectures = len(syllabus.available_lectures)
            self._progress = WorkflowProgressDTO(
                stage="condensing_lectures",
                completed_steps=0,
                total_steps=total_lectures + 1,
                message=f"Condensing {total_lectures} lectures",
            )

            condensed: List[LectureStudySummary] = []
            for start in range(0, total_lectures, MAX_CONCURRENT_LECTURE_ACTIVITIES):
                wave = syllabus.available_lectures[start : start + MAX_CONCURRENT_LECTURE_ACTIVITIES]
                wave_results = await asyncio.gather(
                    *[
                        workflow.execute_activity_method(
                            StudentWorkflowActivities.condense_lecture_for_study_plan,
                            args=[
                                lec.lecture_id,
                                syllabus.course_name,
                                input_dto.goal,
                                input_dto.student_id,
                                input_dto.workflow_id,
                            ],
                            start_to_close_timeout=timedelta(seconds=90),
                            retry_policy=LLM_RETRY,
                        )
                        for lec in wave
                    ]
                )
                condensed.extend(wave_results)
                self._progress = WorkflowProgressDTO(
                    stage="condensing_lectures",
                    completed_steps=len(condensed),
                    total_steps=total_lectures + 1,
                    message=f"Condensed {len(condensed)}/{total_lectures} lectures",
                )

            self._progress = WorkflowProgressDTO(
                stage="synthesizing_plan",
                completed_steps=total_lectures,
                total_steps=total_lectures + 1,
                message="Synthesizing personalized study schedule",
            )
            artifact_out: WorkflowArtifactOutputDTO = await workflow.execute_activity_method(
                StudentWorkflowActivities.synthesize_and_save_study_plan,
                args=[condensed, syllabus, persona, input_dto],
                start_to_close_timeout=timedelta(minutes=3),
                heartbeat_timeout=timedelta(seconds=75),
                retry_policy=HEAVY_LLM_RETRY,
            )

            await _notify_session_if_present(
                input_dto.student_id,
                input_dto.session_id,
                f"Your {input_dto.days_available}-day study plan for {syllabus.course_name} is ready.",
            )
            self._progress = WorkflowProgressDTO(
                stage="completed",
                completed_steps=total_lectures + 1,
                total_steps=total_lectures + 1,
                message="Study plan completed",
            )
            return artifact_out
        except Exception as exc:
            self._progress = WorkflowProgressDTO(stage="failed", message=str(exc))
            await _mark_failed(input_dto.workflow_id, exc)
            raise


@workflow.defn
class CourseQuizWorkflow:
    def __init__(self) -> None:
        self._progress = WorkflowProgressDTO(stage="queued", message="Queued")

    @workflow.query
    def get_progress(self) -> WorkflowProgressDTO:
        return self._progress

    @workflow.run
    async def run(self, input_dto: CourseQuizWorkflowInput) -> WorkflowArtifactOutputDTO:
        try:
            self._progress = WorkflowProgressDTO(stage="running", message="Loading course syllabus")
            workflow.logger.info(f"Starting CourseQuizWorkflow for course='{input_dto.course_id}'")
            await workflow.execute_activity_method(
                StudentWorkflowActivities.mark_artifact_running,
                input_dto.workflow_id,
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=FAST_DB_RETRY,
            )

            syllabus: SyllabusSnapshotDTO = await workflow.execute_activity_method(
                StudentWorkflowActivities.load_course_syllabus,
                args=[input_dto.course_id, input_dto.lecture_ids],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=EXTERNAL_FETCH_RETRY,
            )

            allocations = _allocate_question_quotas(syllabus.available_lectures, input_dto.num_questions)
            total_waves = len(allocations)
            self._progress = WorkflowProgressDTO(
                stage="generating_questions",
                completed_steps=0,
                total_steps=total_waves + 1,
                message=f"Generating quiz items across {total_waves} lectures",
            )

            candidates: List[LectureQuizChunkOutput] = []
            for start in range(0, total_waves, MAX_CONCURRENT_LECTURE_ACTIVITIES):
                wave = allocations[start : start + MAX_CONCURRENT_LECTURE_ACTIVITIES]
                wave_results = await asyncio.gather(
                    *[
                        workflow.execute_activity_method(
                            StudentWorkflowActivities.generate_lecture_quiz_items,
                            args=[
                                lec.lecture_id,
                                quota,
                                input_dto.difficulty,
                                input_dto.question_types,
                                input_dto.focus_topics,
                                input_dto.student_id,
                                input_dto.workflow_id,
                            ],
                            start_to_close_timeout=timedelta(seconds=90),
                            retry_policy=LLM_RETRY,
                        )
                        for lec, quota in wave
                    ]
                )
                candidates.extend(wave_results)
                self._progress = WorkflowProgressDTO(
                    stage="generating_questions",
                    completed_steps=len(candidates),
                    total_steps=total_waves + 1,
                    message=f"Generated items for {len(candidates)}/{total_waves} lectures",
                )

            self._progress = WorkflowProgressDTO(
                stage="curating_exam",
                completed_steps=total_waves,
                total_steps=total_waves + 1,
                message="Curating and deduplicating final exam",
            )
            artifact_out: WorkflowArtifactOutputDTO = await workflow.execute_activity_method(
                StudentWorkflowActivities.curate_and_save_quiz,
                args=[candidates, syllabus, input_dto],
                start_to_close_timeout=timedelta(minutes=3),
                heartbeat_timeout=timedelta(seconds=75),
                retry_policy=HEAVY_LLM_RETRY,
            )

            await _notify_session_if_present(
                input_dto.student_id,
                input_dto.session_id,
                f"Your {input_dto.num_questions}-question {input_dto.difficulty} quiz for {syllabus.course_name} is ready.",
            )
            self._progress = WorkflowProgressDTO(
                stage="completed",
                completed_steps=total_waves + 1,
                total_steps=total_waves + 1,
                message="Course quiz completed",
            )
            return artifact_out
        except Exception as exc:
            self._progress = WorkflowProgressDTO(stage="failed", message=str(exc))
            await _mark_failed(input_dto.workflow_id, exc)
            raise


@workflow.defn
class WeaknessRemediationWorkflow:
    def __init__(self) -> None:
        self._progress = WorkflowProgressDTO(stage="queued", message="Queued")

    @workflow.query
    def get_progress(self) -> WorkflowProgressDTO:
        return self._progress

    @workflow.run
    async def run(self, input_dto: WeaknessRemediationWorkflowInput) -> WorkflowArtifactOutputDTO:
        try:
            self._progress = WorkflowProgressDTO(
                stage="loading_history",
                completed_steps=0,
                total_steps=4,
                message="Loading course syllabus and student history",
            )
            workflow.logger.info(f"Starting WeaknessRemediationWorkflow for course='{input_dto.course_id}'")
            await workflow.execute_activity_method(
                StudentWorkflowActivities.mark_artifact_running,
                input_dto.workflow_id,
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=FAST_DB_RETRY,
            )

            syllabus, history = await asyncio.gather(
                workflow.execute_activity_method(
                    StudentWorkflowActivities.load_course_syllabus,
                    args=[input_dto.course_id, None],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=EXTERNAL_FETCH_RETRY,
                ),
                workflow.execute_activity_method(
                    StudentWorkflowActivities.load_student_profile_and_history,
                    args=[input_dto.student_id, input_dto.course_id],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=EXTERNAL_FETCH_RETRY,
                ),
            )

            self._progress = WorkflowProgressDTO(
                stage="diagnosing_gaps",
                completed_steps=1,
                total_steps=4,
                message="Diagnosing weak concepts",
            )
            diagnosis: GapDiagnosisOutput = await workflow.execute_activity_method(
                StudentWorkflowActivities.diagnose_student_gaps,
                args=[history, syllabus, input_dto],
                start_to_close_timeout=timedelta(seconds=90),
                retry_policy=LLM_RETRY,
            )

            self._progress = WorkflowProgressDTO(
                stage="retrieving_context",
                completed_steps=2,
                total_steps=4,
                message="Retrieving targeted lecture excerpts",
            )
            retrieved_contexts: List[Dict[str, Any]] = await workflow.execute_activity_method(
                StudentWorkflowActivities.retrieve_remediation_context,
                args=[syllabus.course_id, diagnosis.retrieval_queries],
                start_to_close_timeout=timedelta(minutes=3),
                heartbeat_timeout=timedelta(seconds=45),
                retry_policy=VDB_SEARCH_RETRY,
            )

            diagnosis_basis = {
                "past_eval_queries": len(history.recent_queries),
                "archived_sessions": len(history.session_summaries),
                "lectures_inspected": len(syllabus.available_lectures),
            }
            self._progress = WorkflowProgressDTO(
                stage="synthesizing_guide",
                completed_steps=3,
                total_steps=4,
                message="Building focused revision pack",
            )
            artifact_out: WorkflowArtifactOutputDTO = await workflow.execute_activity_method(
                StudentWorkflowActivities.synthesize_and_save_remediation_guide,
                args=[
                    diagnosis,
                    retrieved_contexts,
                    diagnosis_basis,
                    history.persona,
                    syllabus,
                    input_dto,
                ],
                start_to_close_timeout=timedelta(minutes=3),
                heartbeat_timeout=timedelta(seconds=75),
                retry_policy=HEAVY_LLM_RETRY,
            )

            await _notify_session_if_present(
                input_dto.student_id,
                input_dto.session_id,
                f"Your focused revision pack for {syllabus.course_name} is ready.",
            )
            self._progress = WorkflowProgressDTO(
                stage="completed",
                completed_steps=4,
                total_steps=4,
                message="Revision pack completed",
            )
            return artifact_out
        except Exception as exc:
            self._progress = WorkflowProgressDTO(stage="failed", message=str(exc))
            await _mark_failed(input_dto.workflow_id, exc)
            raise
