from datetime import datetime, timezone
from typing import List

from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from temporalio import activity

from models.evaluation_model import EvaluationMetricsLayer
from repositories.evaluation_repo import EvaluationRepo
from temporal.constants import to_temporal_error

from .schemas import RAGEvalJudgeOutput

_EVAL_JUDGE_PROMPT = ChatPromptTemplate.from_messages([
    (
        "system",
        (
            "You are an objective RAG evaluation judge. Score the assistant's response strictly "
            "from 0.0 to 1.0 on faithfulness (groundedness in retrieved context), answer_relevancy "
            "(directly answering the user query), and context_precision (relevance of retrieved context)."
        ),
    ),
    (
        "human",
        (
            "USER QUERY:\n{user_query}\n\n"
            "RETRIEVED CONTEXT:\n{final_context}\n\n"
            "FINAL ANSWER:\n{final_answer}"
        ),
    ),
])


class EvalActivities:
    def __init__(
        self,
        evaluation_repo: EvaluationRepo,
        eval_llm: ChatOpenAI,
        judge_model_name: str,
    ) -> None:
        self.evaluation_repo = evaluation_repo
        self.judge_model_name = judge_model_name
        self.judge_chain = _EVAL_JUDGE_PROMPT | eval_llm.with_structured_output(
            RAGEvalJudgeOutput,
            method="function_calling",
        )

    @activity.defn
    async def fetch_unevaluated_eval_ids(self, limit: int) -> List[str]:
        try:
            sessions = await self.evaluation_repo.get_unevaluated_sessions(limit=limit)
            return [s.iid for s in sessions if s.iid]
        except Exception as exc:
            raise to_temporal_error(exc) from exc

    @activity.defn
    async def evaluate_single_rag_session(self, eval_id: str) -> bool:
        try:
            doc = await self.evaluation_repo.get_eval_session_by_id(eval_id)
            if doc is None or doc.evaluation.is_evaluated:
                return False

            final_context = (doc.retrieval.final_context or "").strip()
            is_non_rag_turn = (
                (doc.turn_type is not None and doc.turn_type != "rag_answer")
                or not final_context
            )
            if is_non_rag_turn:
                skipped_reason = doc.turn_type or "empty_retrieved_context"
                skip_metrics = EvaluationMetricsLayer(
                    is_evaluated=True,
                    evaluated_at=datetime.now(timezone.utc),
                    skipped_reason=skipped_reason,
                    judge_info={
                        "framework": "system_rule",
                        "skipped_reason": skipped_reason,
                    },
                    metrics={},
                )
                await self.evaluation_repo.update_evaluation_results(eval_id, skip_metrics)
                activity.logger.info(
                    "Skipped non-RAG session '%s' from LLM judge (reason=%s).",
                    eval_id,
                    skipped_reason,
                )
                return False

            judge_output: RAGEvalJudgeOutput = await self.judge_chain.ainvoke(
                {
                    "user_query": doc.request.user_query,
                    "final_context": final_context,
                    "final_answer": doc.generation.final_answer,
                },
                config={
                    "run_name": "RAG Eval Judge Run",
                    "metadata": {"eval_id": eval_id, "session_id": doc.request.session_id},
                },
            )

            eval_metrics = EvaluationMetricsLayer(
                is_evaluated=True,
                evaluated_at=datetime.now(timezone.utc),
                judge_info={
                    "framework": "eduhub_llm_judge",
                    "model": self.judge_model_name,
                    "reason": judge_output.reason,
                },
                metrics={
                    "faithfulness": round(float(judge_output.faithfulness), 4),
                    "answer_relevancy": round(float(judge_output.answer_relevancy), 4),
                    "context_precision": round(float(judge_output.context_precision), 4),
                },
            )
            updated = await self.evaluation_repo.update_evaluation_results(eval_id, eval_metrics)
            return updated
        except Exception as exc:
            raise to_temporal_error(exc) from exc
