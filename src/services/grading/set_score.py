from typing import Any, Dict, List, Optional

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_openai import ChatOpenAI

from core import Settings
from integrations.llm import LCOpenAI
from models import AnswerModel
from repositories.answer_repo import AnswerRepo
from schemas import (
    BatchGradingRequest,
    BatchGradingResponse,
    GradingRequest,
    GradingResponse,
)
from services.grading.grading_chain import GradingOutput, build_requery_chain
from services.grading.grading_exceptions import (
    GradingException,
    GradingProcessingError,
    ReferenceAnswerNotFoundError,
)
from services.service_exceptions import ServiceException


class SetScoreService:
    def __init__(
        self,
        answer_repo: AnswerRepo,
        settings: Settings,
        lc_openai_client: LCOpenAI,
        prompt: Optional[ChatPromptTemplate] = None,
        max_retries: int = 0,
    ) -> None:
        self.answer_repo: AnswerRepo = answer_repo
        self.llm: ChatOpenAI = lc_openai_client.get_langchain_llm(
            model=settings.get_model_for("grading"),
            top_p=0.1,
            temperature=0.0,
            max_retries=max_retries,
        )
        self.prompt = prompt
        self.grading_chain: Runnable = build_requery_chain(self.llm, prompt=self.prompt)

    async def fetch_references(self, question_ids: List[str]) -> Dict[str, Dict[str, str]]:
        unique_ids = list(dict.fromkeys(question_ids))
        references: Dict[str, Dict[str, str]] = {}
        for qid in unique_ids:
            reference_answer: Optional[AnswerModel] = await self.answer_repo.get_answer(qid)
            if reference_answer is None:
                raise ReferenceAnswerNotFoundError(question_id=qid)
            references[qid] = {
                "question": reference_answer.question,
                "text": reference_answer.text.strip(),
            }
        return references

    async def grade_items(
        self,
        items: List[GradingRequest],
        references: Dict[str, Dict[str, str]],
        threshold: float,
    ) -> List[GradingResponse]:
        if not items:
            return []

        try:
            inputs: List[Dict[str, Any]] = []
            configs: List[RunnableConfig] = []

            for item in items:
                if item.question_id not in references:
                    raise ReferenceAnswerNotFoundError(question_id=item.question_id)
                ref = references[item.question_id]
                inputs.append({
                    "question": ref["question"],
                    "reference_answer": ref["text"],
                    "student_answer": item.answer.strip(),
                })
                configs.append(
                    RunnableConfig(
                        run_name="grade_batch_run",
                        metadata={
                            "question_id": item.question_id,
                            "batch_type": "essay_grading",
                        },
                        tags=["batch_grading", "essay"],
                    )
                )

            grading_outputs: List[GradingOutput] = await self.grading_chain.abatch(inputs, config=configs)

            results: List[GradingResponse] = []
            for item, output in zip(items, grading_outputs):
                ref = references[item.question_id]
                total_score: float = output.score / 100.0
                if total_score < threshold:
                    total_score = 0.0

                results.append(
                    GradingResponse(
                        question_id=item.question_id,
                        score=total_score,
                        feedback=output.feedback,
                        reference_answer=ref["text"],
                        student_answer=item.answer.strip(),
                    )
                )
            return results
        except (GradingException, ServiceException):
            raise
        except Exception as exc:
            raise GradingProcessingError(
                message="Batch grading processing failed",
                details={"error": str(exc)},
            ) from exc

    async def batch_grade(self, payload: BatchGradingRequest) -> BatchGradingResponse:
        try:
            references = await self.fetch_references([item.question_id for item in payload.items])
            results = await self.grade_items(payload.items, references, payload.threshold)
            return BatchGradingResponse(results=results)
        except (GradingException, ServiceException):
            raise
        except Exception as exc:
            raise GradingProcessingError(
                message="Batch grading processing failed",
                details={"error": str(exc)},
            ) from exc
