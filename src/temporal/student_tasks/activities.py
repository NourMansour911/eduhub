from typing import Any, Awaitable, Dict, List, Optional, TypeVar

from temporalio import activity

from services.tasks.chains import GapDiagnosisOutput, LectureQuizChunkOutput, LectureStudySummary, TopicRetrievalQuery
from services.tasks.student_study_service import StudentStudyService
from temporal.constants import to_temporal_error
from temporal.student_tasks.schemas import (
    CourseQuizWorkflowInput,
    StudentHistorySnapshotDTO,
    StudyPlanWorkflowInput,
    SyllabusSnapshotDTO,
    WeaknessRemediationWorkflowInput,
    WorkflowArtifactOutputDTO,
)

_T = TypeVar("_T")


class StudentWorkflowActivities:
    def __init__(self, study_service: StudentStudyService):
        self.study_service = study_service

    @staticmethod
    async def _run(coro: Awaitable[_T]) -> _T:
        try:
            return await coro
        except Exception as exc:
            # ServiceException and Temporal ActivityWorker already log failures; avoid duplicate logs
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def mark_artifact_running(self, workflow_id: str) -> bool:
        return await self._run(self.study_service.mark_artifact_running(workflow_id))

    @activity.defn
    async def mark_artifact_failed(self, workflow_id: str, error_message: str) -> bool:
        return await self._run(self.study_service.mark_artifact_failed(workflow_id, error_message))

    @activity.defn
    async def load_course_syllabus(
        self,
        course_id: str,
        lecture_ids_filter: Optional[List[str]] = None,
    ) -> SyllabusSnapshotDTO:
        return await self._run(
            self.study_service.load_course_syllabus(course_id, lecture_ids_filter=lecture_ids_filter)
        )

    @activity.defn
    async def load_student_persona(self, student_id: str) -> Optional[str]:
        return await self._run(self.study_service.load_student_persona(student_id))

    @activity.defn
    async def load_student_profile_and_history(
        self,
        student_id: str,
        course_id: str,
    ) -> StudentHistorySnapshotDTO:
        return await self._run(
            self.study_service.load_student_profile_and_history(student_id=student_id, course_id=course_id)
        )

    @activity.defn
    async def condense_lecture_for_study_plan(
        self,
        lecture_id: str,
        course_name: str,
        goal: str,
        student_id: str,
        workflow_id: str,
    ) -> LectureStudySummary:
        return await self._run(
            self.study_service.condense_lecture_for_study_plan(
                lecture_id=lecture_id,
                course_name=course_name,
                goal=goal,
                student_id=student_id,
                workflow_id=workflow_id,
            )
        )

    @activity.defn
    async def synthesize_and_save_study_plan(
        self,
        condensed_lectures: List[LectureStudySummary],
        syllabus: SyllabusSnapshotDTO,
        persona: Optional[str],
        workflow_input: StudyPlanWorkflowInput,
    ) -> WorkflowArtifactOutputDTO:
        activity.heartbeat(f"Synthesizing study plan for {syllabus.course_id}")
        return await self._run(
            self.study_service.synthesize_and_save_study_plan(
                condensed_lectures=condensed_lectures,
                syllabus=syllabus,
                persona=persona,
                workflow_input=workflow_input,
            )
        )

    @activity.defn
    async def generate_lecture_quiz_items(
        self,
        lecture_id: str,
        question_quota: int,
        difficulty: str,
        question_types: List[str],
        focus_topics: Optional[str],
        student_id: str,
        workflow_id: str,
    ) -> LectureQuizChunkOutput:
        return await self._run(
            self.study_service.generate_lecture_quiz_items(
                lecture_id=lecture_id,
                question_quota=question_quota,
                difficulty=difficulty,
                question_types=question_types,
                focus_topics=focus_topics,
                student_id=student_id,
                workflow_id=workflow_id,
            )
        )

    @activity.defn
    async def curate_and_save_quiz(
        self,
        candidate_chunks: List[LectureQuizChunkOutput],
        syllabus: SyllabusSnapshotDTO,
        workflow_input: CourseQuizWorkflowInput,
    ) -> WorkflowArtifactOutputDTO:
        activity.heartbeat(f"Curating mock exam for {syllabus.course_id}")
        return await self._run(
            self.study_service.curate_and_save_quiz(
                candidate_chunks=candidate_chunks,
                syllabus=syllabus,
                workflow_input=workflow_input,
            )
        )

    @activity.defn
    async def diagnose_student_gaps(
        self,
        student_history: StudentHistorySnapshotDTO,
        syllabus: SyllabusSnapshotDTO,
        workflow_input: WeaknessRemediationWorkflowInput,
    ) -> GapDiagnosisOutput:
        return await self._run(
            self.study_service.diagnose_student_gaps(
                student_history=student_history,
                syllabus=syllabus,
                workflow_input=workflow_input,
            )
        )

    @activity.defn
    async def retrieve_remediation_context(
        self,
        course_id: str,
        retrieval_queries: List[TopicRetrievalQuery],
    ) -> List[Dict[str, Any]]:
        return await self._run(
            self.study_service.retrieve_remediation_context(
                course_id=course_id,
                retrieval_queries=retrieval_queries,
                heartbeat_cb=activity.heartbeat,
            )
        )

    @activity.defn
    async def synthesize_and_save_remediation_guide(
        self,
        diagnosis: GapDiagnosisOutput,
        retrieved_contexts: List[Dict[str, Any]],
        diagnosis_basis: Dict[str, int],
        persona: Optional[str],
        syllabus: SyllabusSnapshotDTO,
        workflow_input: WeaknessRemediationWorkflowInput,
    ) -> WorkflowArtifactOutputDTO:
        activity.heartbeat(f"Synthesizing remediation guide for {syllabus.course_id}")
        return await self._run(
            self.study_service.synthesize_and_save_remediation_guide(
                diagnosis=diagnosis,
                retrieved_contexts=retrieved_contexts,
                diagnosis_basis=diagnosis_basis,
                persona=persona,
                syllabus=syllabus,
                workflow_input=workflow_input,
            )
        )

    @activity.defn
    async def notify_active_session_if_present(
        self,
        student_id: str,
        session_id: Optional[str],
        summary_note: str,
    ) -> bool:
        return await self._run(
            self.study_service.notify_active_session_if_present(
                student_id=student_id,
                session_id=session_id,
                summary_note=summary_note,
            )
        )
