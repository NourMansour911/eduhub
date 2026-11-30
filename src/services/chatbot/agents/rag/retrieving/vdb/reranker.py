from typing import Any, Dict, List

import cohere
import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from helpers.logger import get_logger

logger = get_logger(__name__)


def _is_transient_rerank_error(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError, TimeoutError, ConnectionError)):
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code is not None:
        return int(status_code) in (429, 500, 502, 503, 504)
    return False


class Reranker:
    def __init__(self, api_key: str, model: str = "rerank-english-v3.0"):
        self.client = cohere.AsyncClient(api_key)
        self.model = model

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.3, min=0.3, max=2.0),
        retry=retry_if_exception(_is_transient_rerank_error),
    )
    async def rerank(
        self,
        query: str,
        documents: List[Dict[str, Any]],
        top_k: int,
    ) -> List[Dict[str, Any]]:
        if not documents:
            return []

        query = (query or "").strip()
        if not query:
            return documents[:top_k]

        texts = [str(doc.get("text", "")) for doc in documents]
        doc_map = {i: doc for i, doc in enumerate(documents)}

        logger.info(f"Reranking {len(texts)} documents with Cohere...")

        response = await self.client.rerank(
            model=self.model,
            query=query,
            documents=texts,
            top_n=min(top_k, len(documents)),
        )

        reranked_docs = []
        for item in response.results:
            idx = item.index
            doc = doc_map[idx].copy()

            reranked_docs.append(
                {
                    "id": doc.get("id"),
                    "text": doc.get("text"),
                    "metadata": doc.get("metadata", {}),
                    "score": doc.get("score"),
                    "rerank_score": getattr(item, "relevance_score", None),
                }
            )

        return reranked_docs
