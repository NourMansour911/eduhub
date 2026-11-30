from collections import defaultdict
import math
from typing import Any, Callable, Dict, List, Optional, Tuple


class BM25Encoder:
    def __init__(
        self,
        k1: float = 1.5,
        b: float = 0.75,
        tokenizer: Optional[Callable[[str], List[str]]] = None,
    ):
        self.k1 = k1
        self.b = b
        self.vocab: Dict[str, int] = {}
        self.df: Dict[str, int] = {}
        self.idf: Dict[str, float] = {}
        self.avg_doc_len: float = 0.0
        self.doc_count: int = 0
        self._tokenizer = tokenizer
        self.nlp = None

    def _get_nlp(self):
        if self.nlp is None:
            import spacy

            self.nlp = spacy.load("en_core_web_sm", disable=["ner", "parser"])
        return self.nlp

    def _tokenize(self, text: str) -> List[str]:
        if self._tokenizer is not None:
            return self._tokenizer(text)
        doc = self._get_nlp()(text.lower())
        return [
            token.lemma_
            for token in doc
            if not token.is_stop and token.is_alpha
        ]

    def _recompute_idf(self) -> None:
        self.idf = {
            term: math.log((self.doc_count - freq + 0.5) / (freq + 0.5) + 1)
            for term, freq in self.df.items()
        }

    def fit(self, documents: List[str]) -> None:
        self.vocab = {}
        self.df = {}
        self.idf = {}
        self.avg_doc_len = 0.0
        self.doc_count = 0
        self.fit_append(documents)

    def fit_append(self, documents: List[str]) -> None:
        # Preserve existing vocab term indices when appending new documents
        if not documents:
            return

        total_tokens_prev = self.avg_doc_len * self.doc_count
        new_tokens_total = 0

        for doc_text in documents:
            tokens = self._tokenize(doc_text)
            new_tokens_total += len(tokens)
            for token in set(tokens):
                self.df[token] = self.df.get(token, 0) + 1
                if token not in self.vocab:
                    self.vocab[token] = len(self.vocab)

        self.doc_count += len(documents)
        self.avg_doc_len = (
            (total_tokens_prev + new_tokens_total) / self.doc_count
            if self.doc_count > 0
            else 1.0
        ) or 1.0
        self._recompute_idf()

    def encode(self, text: str) -> Tuple[List[int], List[float]]:
        tokens = self._tokenize(text)
        tf: Dict[str, int] = defaultdict(int)

        for t in tokens:
            if t in self.vocab:
                tf[t] += 1

        indices: List[int] = []
        values: List[float] = []
        doc_len = len(tokens)
        avg_len = self.avg_doc_len or 1.0

        for term, freq in tf.items():
            idf = self.idf.get(term, 0.0)
            numerator = freq * (self.k1 + 1)
            denominator = freq + self.k1 * (1 - self.b + self.b * (doc_len / avg_len))
            score = idf * (numerator / denominator)
            indices.append(self.vocab[term])
            values.append(score)

        return indices, values

    def to_dict(self) -> Dict[str, Any]:
        return {
            "k1": self.k1,
            "b": self.b,
            "vocab": self.vocab,
            "df": self.df,
            "idf": self.idf,
            "avg_doc_len": self.avg_doc_len,
            "doc_count": self.doc_count,
        }

    @classmethod
    def from_dict(
        cls,
        data: Dict[str, Any],
        tokenizer: Optional[Callable[[str], List[str]]] = None,
    ) -> "BM25Encoder":
        encoder = cls(
            k1=float(data.get("k1", 1.5)),
            b=float(data.get("b", 0.75)),
            tokenizer=tokenizer,
        )
        encoder.vocab = {str(k): int(v) for k, v in data.get("vocab", {}).items()}
        encoder.df = {str(k): int(v) for k, v in data.get("df", {}).items()}
        encoder.idf = {str(k): float(v) for k, v in data.get("idf", {}).items()}
        encoder.avg_doc_len = float(data.get("avg_doc_len", 0.0))
        encoder.doc_count = int(data.get("doc_count", 0))
        if not encoder.df and encoder.vocab:
            # Backward-compatible recovery if df wasn't serialized in an older snapshot
            encoder.df = {term: 1 for term in encoder.vocab}
        return encoder
