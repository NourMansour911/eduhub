import asyncio
from typing import Any, Callable, Dict, List, Optional, Tuple

from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI

from core.plans import get_user_plan_config
from core.settings import Settings
from enums.vdb_collection_enum import VDBCollectionEnum
from helpers.logger import get_logger
from integrations.llm import LCOpenAI, PromptRegistry
from integrations.redis_provider import RedisProvider
from models.student_artifact_model import CourseQuizResult, StudyPlanResult, WeaknessRemediationResult
from repositories.evaluation_repo import EvaluationRepo
from repositories.lecture_repo import LectureRepo
from repositories.student_artifact_repo import StudentArtifactRepo
from repositories.student_persona_repo import StudentPersonaRepo
from services.chatbot.agents.rag.retrieving.sql.sql_server_calling import SqlServerCalling
from services.chatbot.agents.rag.retrieving.vdb.search_service import SearchService
from services.service_exceptions import ServiceException
from services.summarize.summarize_exceptions import SummarizeNotFoundError
from services.summarize.summarize_service import SummarizeService
from services.tasks.chains import (
    GapDiagnosisOutput,
    LectureQuizChunkOutput,
    LectureStudySummary,
    TopicRetrievalQuery,
    build_gap_diagnosis_chain,
    build_lecture_condensation_chain,
    build_lecture_quiz_chain,
    build_quiz_curation_chain,
    build_remediation_synthesis_chain,
    build_study_plan_synthesis_chain,
)
from services.tasks.task_exceptions import InsufficientCourseDataError
from temporal.student_tasks.schemas import (
    CourseQuizWorkflowInput,
    LectureRefDTO,
    StudentHistorySnapshotDTO,
    StudyPlanWorkflowInput,
    SyllabusSnapshotDTO,
    WeaknessRemediationWorkflowInput,
    WorkflowArtifactOutputDTO,
)

logger = get_logger(__name__)

_MAX_LECTURE_TEXT_CHARS = 24000


class StudentStudyService:
    def __init__(
        self,
        sql_server_calling: SqlServerCalling,
        lecture_repo: LectureRepo,
        summarize_service: SummarizeService,
        student_persona_repo: StudentPersonaRepo,
        evaluation_repo: EvaluationRepo,
        search_service: SearchService,
        student_artifact_repo: StudentArtifactRepo,
        redis_provider: RedisProvider,
        lc_openai_client: LCOpenAI,
        prompt_registry: Optional[PromptRegistry],
        settings: Settings,
    ):
        self.sql_server_calling = sql_server_calling
        self.lecture_repo = lecture_repo
        self.summarize_service = summarize_service
        self.student_persona_repo = student_persona_repo
        self.evaluation_repo = evaluation_repo
        self.search_service = search_service
        self.student_artifact_repo = student_artifact_repo
        self.redis_provider = redis_provider
        self.lc_openai_client = lc_openai_client
        self.prompt_registry = prompt_registry
        self.settings = settings
        self._llm_cache: Dict[Tuple[str, float], ChatOpenAI] = {}

    def _get_prompt(self, key: str) -> Optional[ChatPromptTemplate]:
        if self.prompt_registry is None:
            return None
        try:
            return self.prompt_registry.get(key)
        except KeyError:
            return None

    def _get_worker_llm(self, model: str, temperature: float) -> ChatOpenAI:
        # Worker LLMs MUST use max_retries=0 so Temporal owns retry scheduling cleanly
        cache_key = (model, temperature)
        if cache_key not in self._llm_cache:
            self._llm_cache[cache_key] = self.lc_openai_client.get_langchain_llm(
                model=model,
                temperature=temperature,
                max_retries=0,
            )
        return self._llm_cache[cache_key]

    def _study_tasks_model(self) -> str:
        return self.settings.get_model_for("study_tasks")

    def _synthesis_model(self, user_plan: str) -> str:
        plan_cfg = get_user_plan_config(user_plan)
        return plan_cfg.model_alias or self._study_tasks_model()

    async def mark_artifact_running(self, workflow_id: str) -> bool:
        return await self.student_artifact_repo.mark_running(workflow_id)

    async def mark_artifact_failed(self, workflow_id: str, error_message: str) -> bool:
        return await self.student_artifact_repo.mark_failed(workflow_id, error_message)

    async def load_course_syllabus(
        self,
        course_id: str,
        lecture_ids_filter: Optional[List[str]] = None,
    ) -> SyllabusSnapshotDTO:
        sql_lectures, mongo_lectures, course_details = await asyncio.gather(
            self.sql_server_calling.get_course_lectures(course_id),
            self.lecture_repo.get_lectures_by_course(course_id),
            self.sql_server_calling.get_course_details(course_id),
        )

        mongo_by_id = {str(doc.lecture_id): doc for doc in mongo_lectures}
        allowed_ids = set(lecture_ids_filter) if lecture_ids_filter else None
        course_name = str(
            (course_details or {}).get("name")
            or (course_details or {}).get("course_name")
            or (mongo_lectures[0].course_name if mongo_lectures else course_id)
        )

        available: List[LectureRefDTO] = []
        missing_titles: List[str] = []
        seen_ids: set[str] = set()

        for idx, sql_item in enumerate(sql_lectures or [], start=1):
            lec_id = str(sql_item.get("id") or sql_item.get("lecture_id") or "").strip()
            lec_title = str(sql_item.get("title") or sql_item.get("name") or lec_id).strip()
            if not lec_id or (allowed_ids is not None and lec_id not in allowed_ids):
                continue
            seen_ids.add(lec_id)
            if lec_id in mongo_by_id:
                m_doc = mongo_by_id[lec_id]
                available.append(
                    LectureRefDTO(
                        lecture_id=lec_id,
                        lecture_name=m_doc.lecture_name or lec_title,
                        order=m_doc.order if m_doc.order is not None else idx,
                    )
                )
            else:
                missing_titles.append(lec_title)

        for idx, m_doc in enumerate(mongo_lectures, start=len(available) + 1):
            if m_doc.lecture_id in seen_ids:
                continue
            if allowed_ids is not None and m_doc.lecture_id not in allowed_ids:
                continue
            available.append(
                LectureRefDTO(
                    lecture_id=m_doc.lecture_id,
                    lecture_name=m_doc.lecture_name,
                    order=m_doc.order if m_doc.order is not None else idx,
                )
            )

        available.sort(key=lambda item: (item.order, item.lecture_name))
        if not available:
            raise InsufficientCourseDataError(
                message=f"No ingested lectures found in course '{course_name}' matching your request.",
                details={
                    "course_id": course_id,
                    "missing_lectures": missing_titles,
                    "lecture_ids_filter": lecture_ids_filter,
                },
            )

        return SyllabusSnapshotDTO(
            course_id=course_id,
            course_name=course_name,
            available_lectures=available,
            missing_lecture_titles=missing_titles,
        )

    async def load_student_persona(self, student_id: str) -> Optional[str]:
        doc = await self.student_persona_repo.get_persona_by_student_id(student_id)
        return doc.persona if doc else None

    async def load_student_profile_and_history(
        self,
        student_id: str,
        course_id: str,
    ) -> StudentHistorySnapshotDTO:
        persona_task = self.load_student_persona(student_id)
        eval_task = self.evaluation_repo.get_recent_student_sessions(student_id, limit=25)

        async def _safe_session_vdb_search() -> List[str]:
            try:
                hits = await self.search_service.search_by_metadata_field(
                    collection_name=VDBCollectionEnum.SESSIONS.value,
                    field_name="user_id",
                    field_value=student_id,
                    limit=5,
                    query_text=course_id,
                    rewrite_mode="session_summary",
                )
                return [item.text for item in hits if item.text]
            except ServiceException as exc:
                logger.warning(
                    "Session VDB lookup returned empty/skipped for student '%s': %s",
                    student_id,
                    exc.message,
                )
                return []

        persona, eval_sessions, session_summaries = await asyncio.gather(
            persona_task,
            eval_task,
            _safe_session_vdb_search(),
        )

        recent_queries = [
            {
                "user_query": sess.request.user_query,
                "final_answer_preview": (sess.generation.final_answer or "")[:240],
                "created_at": sess.created_at.isoformat(),
            }
            for sess in eval_sessions
        ]
        return StudentHistorySnapshotDTO(
            persona=persona,
            recent_queries=recent_queries,
            session_summaries=session_summaries,
        )

    async def _load_lecture_material(self, lecture_id: str) -> tuple[str, str]:
        lecture_doc = await self.lecture_repo.get_lecture_by_lecture_id(lecture_id)
        lecture_name = lecture_doc.lecture_name if lecture_doc else lecture_id

        summary_text = ""
        try:
            summary_text = await self.summarize_service.get_summary(lecture_id, level=2)
        except SummarizeNotFoundError:
            summary_text = ""

        raw_content = (lecture_doc.content if lecture_doc else "") or ""
        material = summary_text.strip() or raw_content[:_MAX_LECTURE_TEXT_CHARS].strip()
        if not material:
            raise InsufficientCourseDataError(
                message=f"Lecture '{lecture_id}' has no summary or content available.",
                details={"lecture_id": lecture_id},
            )
        return lecture_name, material

    async def condense_lecture_for_study_plan(
        self,
        lecture_id: str,
        course_name: str,
        goal: str,
        student_id: str,
        workflow_id: str,
    ) -> LectureStudySummary:
        lecture_name, material = await self._load_lecture_material(lecture_id)
        llm = self._get_worker_llm(self._study_tasks_model(), temperature=0.1).bind(
            extra_body={"user": student_id}
        )
        chain = build_lecture_condensation_chain(llm, prompt=self._get_prompt("study-plan-map"))
        result: LectureStudySummary = await chain.ainvoke(
            {
                "course_name": course_name,
                "goal": goal,
                "lecture_id": lecture_id,
                "lecture_name": lecture_name,
                "lecture_content": material,
            },
            config={
                "run_name": "Study Plan Map Chain",
                "metadata": {"student_id": student_id, "workflow_id": workflow_id, "lecture_id": lecture_id},
            },
        )
        return result

    async def synthesize_and_save_study_plan(
        self,
        condensed_lectures: List[LectureStudySummary],
        syllabus: SyllabusSnapshotDTO,
        persona: Optional[str],
        workflow_input: StudyPlanWorkflowInput,
    ) -> WorkflowArtifactOutputDTO:
        llm = self._get_worker_llm(self._synthesis_model(workflow_input.user_plan), temperature=0.2).bind(
            extra_body={"user": workflow_input.student_id}
        )
        chain = build_study_plan_synthesis_chain(llm, prompt=self._get_prompt("study-plan-reduce"))
        condensed_payload = [item.model_dump(mode="json") for item in condensed_lectures]
        plan_result: StudyPlanResult = await chain.ainvoke(
            {
                "course_id": syllabus.course_id,
                "course_name": syllabus.course_name,
                "goal": workflow_input.goal,
                "days_available": workflow_input.days_available,
                "hours_per_day": workflow_input.hours_per_day,
                "student_persona": persona or "No stored persona yet.",
                "missing_lectures": syllabus.missing_lecture_titles,
                "condensed_lectures": condensed_payload,
            },
            config={
                "run_name": "Study Plan Reduce Chain",
                "metadata": {
                    "student_id": workflow_input.student_id,
                    "workflow_id": workflow_input.workflow_id,
                    "course_id": syllabus.course_id,
                },
            },
        )
        if syllabus.missing_lecture_titles and not plan_result.missing_lectures:
            plan_result.missing_lectures = syllabus.missing_lecture_titles

        await self.student_artifact_repo.mark_completed(
            workflow_input.workflow_id,
            plan_result.model_dump(mode="json"),
        )
        return WorkflowArtifactOutputDTO(
            workflow_id=workflow_input.workflow_id,
            artifact_id=workflow_input.workflow_id,
            status="completed",
        )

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
        lecture_name, material = await self._load_lecture_material(lecture_id)

        topic_excerpts = ""
        if focus_topics and focus_topics.strip():
            hits = await self.search_service.search_by_metadata_field(
                collection_name=VDBCollectionEnum.LECTURES.value,
                field_name="lecture_id",
                field_value=lecture_id,
                limit=4,
                query_text=focus_topics.strip(),
                rewrite_mode="lecture_search",
            )
            topic_excerpts = "\n\n".join(hit.text for hit in hits if hit.text)

        llm = self._get_worker_llm(self._study_tasks_model(), temperature=0.3).bind(
            extra_body={"user": student_id}
        )
        chain = build_lecture_quiz_chain(llm, prompt=self._get_prompt("quiz-map"))
        result: LectureQuizChunkOutput = await chain.ainvoke(
            {
                "lecture_id": lecture_id,
                "lecture_name": lecture_name,
                "question_quota": question_quota,
                "difficulty": difficulty,
                "question_types": question_types,
                "focus_topics": focus_topics,
                "lecture_material": material,
                "topic_excerpts": topic_excerpts,
            },
            config={
                "run_name": "Quiz Map Chain",
                "metadata": {"student_id": student_id, "workflow_id": workflow_id, "lecture_id": lecture_id},
            },
        )
        return result

    async def curate_and_save_quiz(
        self,
        candidate_chunks: List[LectureQuizChunkOutput],
        syllabus: SyllabusSnapshotDTO,
        workflow_input: CourseQuizWorkflowInput,
    ) -> WorkflowArtifactOutputDTO:
        llm = self._get_worker_llm(self._synthesis_model(workflow_input.user_plan), temperature=0.1).bind(
            extra_body={"user": workflow_input.student_id}
        )
        chain = build_quiz_curation_chain(llm, prompt=self._get_prompt("quiz-reduce"))
        covered = [
            {"lecture_id": lec.lecture_id, "lecture_name": lec.lecture_name}
            for lec in syllabus.available_lectures
        ]
        candidates_payload = [chunk.model_dump(mode="json") for chunk in candidate_chunks]
        quiz_result: CourseQuizResult = await chain.ainvoke(
            {
                "course_id": syllabus.course_id,
                "course_name": syllabus.course_name,
                "num_questions": workflow_input.num_questions,
                "difficulty": workflow_input.difficulty,
                "question_types": workflow_input.question_types,
                "covered_lectures": covered,
                "candidate_items": candidates_payload,
            },
            config={
                "run_name": "Quiz Reduce Chain",
                "metadata": {
                    "student_id": workflow_input.student_id,
                    "workflow_id": workflow_input.workflow_id,
                    "course_id": syllabus.course_id,
                },
            },
        )

        # Enforce normalized MCQ bounds and requested question type filters
        allowed_types = set(workflow_input.question_types)
        if "mcq" not in allowed_types:
            quiz_result.mcq_questions = []
        if "essay" not in allowed_types:
            quiz_result.essay_questions = []
        for mcq in quiz_result.mcq_questions:
            if mcq.correct_option_index >= len(mcq.options):
                mcq.correct_option_index = 0
        quiz_result.total_questions = len(quiz_result.mcq_questions) + len(quiz_result.essay_questions)
        if not quiz_result.covered_lectures:
            quiz_result.covered_lectures = covered

        await self.student_artifact_repo.mark_completed(
            workflow_input.workflow_id,
            quiz_result.model_dump(mode="json"),
        )
        return WorkflowArtifactOutputDTO(
            workflow_id=workflow_input.workflow_id,
            artifact_id=workflow_input.workflow_id,
            status="completed",
        )

    async def diagnose_student_gaps(
        self,
        student_history: StudentHistorySnapshotDTO,
        syllabus: SyllabusSnapshotDTO,
        workflow_input: WeaknessRemediationWorkflowInput,
    ) -> GapDiagnosisOutput:
        llm = self._get_worker_llm(self._study_tasks_model(), temperature=0.1).bind(
            extra_body={"user": workflow_input.student_id}
        )
        chain = build_gap_diagnosis_chain(llm, prompt=self._get_prompt("gap-diagnosis"))
        syllabus_lines = [
            f"- {lec.lecture_id}: {lec.lecture_name} (order={lec.order})"
            for lec in syllabus.available_lectures
        ]
        diagnosis: GapDiagnosisOutput = await chain.ainvoke(
            {
                "course_id": syllabus.course_id,
                "course_name": syllabus.course_name,
                "focus_area": workflow_input.focus_area,
                "student_persona": student_history.persona,
                "syllabus_summary": "\n".join(syllabus_lines),
                "recent_queries": student_history.recent_queries,
                "session_summaries": student_history.session_summaries,
            },
            config={
                "run_name": "Weakness Gap Diagnosis Chain",
                "metadata": {
                    "student_id": workflow_input.student_id,
                    "workflow_id": workflow_input.workflow_id,
                    "course_id": syllabus.course_id,
                },
            },
        )
        diagnosis.retrieval_queries = diagnosis.retrieval_queries[:5]
        return diagnosis

    async def retrieve_remediation_context(
        self,
        course_id: str,
        retrieval_queries: List[TopicRetrievalQuery],
        heartbeat_cb: Optional[Callable[[str], None]] = None,
    ) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        for idx, rq in enumerate(retrieval_queries[:5], start=1):
            if heartbeat_cb is not None:
                heartbeat_cb(f"Retrieving VDB context query {idx}/{len(retrieval_queries)}")
            field_name = "lecture_id" if rq.lecture_id else "course_id"
            field_value = rq.lecture_id or rq.course_id or course_id
            hits = await self.search_service.search_by_metadata_field(
                collection_name=VDBCollectionEnum.LECTURES.value,
                field_name=field_name,
                field_value=field_value,
                limit=4,
                query_text=rq.query,
                rewrite_mode="lecture_search",
            )
            for hit in hits:
                if hit.id not in seen_ids:
                    seen_ids.add(hit.id)
                    collected.append(hit.model_dump(mode="json"))
        return collected

    async def synthesize_and_save_remediation_guide(
        self,
        diagnosis: GapDiagnosisOutput,
        retrieved_contexts: List[Dict[str, Any]],
        diagnosis_basis: Dict[str, int],
        persona: Optional[str],
        syllabus: SyllabusSnapshotDTO,
        workflow_input: WeaknessRemediationWorkflowInput,
    ) -> WorkflowArtifactOutputDTO:
        llm = self._get_worker_llm(self._synthesis_model(workflow_input.user_plan), temperature=0.2).bind(
            extra_body={"user": workflow_input.student_id}
        )
        chain = build_remediation_synthesis_chain(llm, prompt=self._get_prompt("remediation-guide"))
        guide: WeaknessRemediationResult = await chain.ainvoke(
            {
                "course_id": syllabus.course_id,
                "course_name": syllabus.course_name,
                "student_persona": persona or "General friendly student.",
                "diagnosis_basis": diagnosis_basis,
                "identified_gaps": [gap.model_dump(mode="json") for gap in diagnosis.identified_gaps],
                "retrieved_contexts": retrieved_contexts,
            },
            config={
                "run_name": "Weakness Remediation Synthesis Chain",
                "metadata": {
                    "student_id": workflow_input.student_id,
                    "workflow_id": workflow_input.workflow_id,
                    "course_id": syllabus.course_id,
                },
            },
        )
        guide.diagnosis_basis = diagnosis_basis
        await self.student_artifact_repo.mark_completed(
            workflow_input.workflow_id,
            guide.model_dump(mode="json"),
        )
        return WorkflowArtifactOutputDTO(
            workflow_id=workflow_input.workflow_id,
            artifact_id=workflow_input.workflow_id,
            status="completed",
        )

    async def notify_active_session_if_present(
        self,
        student_id: str,
        session_id: Optional[str],
        summary_note: str,
    ) -> bool:
        if not session_id:
            return False
        try:
            session_dto = await self.redis_provider.get_collection(user_id=student_id, session_id=session_id)
            if session_dto is None:
                return False
            existing_summary = (session_dto.summary or "").strip()
            session_dto.summary = f"{existing_summary}\n\n[Background Task Complete]: {summary_note}".strip()
            await self.redis_provider.save_collection(session_dto, session_id=session_id)
            return True
        except Exception as exc:
            logger.warning("Non-fatal failure notifying session '%s': %s", session_id, exc)
            return False
