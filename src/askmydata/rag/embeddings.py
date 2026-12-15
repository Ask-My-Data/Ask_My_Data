"""Text embeddings for retrieval. The model, its version and its dimension are only set here."""

from collections.abc import Sequence
from typing import Protocol

EMBEDDING_MODEL = "intfloat/multilingual-e5-base"
EMBEDDING_MODEL_REVISION = "d128750597153bb5987e10b1c3493a34e5a4502a"
EMBEDDING_DIMENSIONS = 768


class Embedder(Protocol):
    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector of `EMBEDDING_DIMENSIONS` numbers per text to index."""
        ...

    def embed_query(self, question: str) -> list[float]:
        """The vector of a question, comparable with those of the indexed texts."""
        ...


class E5Embedder:
    """`EMBEDDING_MODEL` on the CPU, through sentence-transformers (dependency group `embeddings`).

    e5 expects `passage: ` before an indexed text and `query: ` before a question.
    """

    def __init__(self) -> None:
        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(
            EMBEDDING_MODEL, revision=EMBEDDING_MODEL_REVISION, device="cpu"
        )

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode([f"passage: {text}" for text in texts])

    def embed_query(self, question: str) -> list[float]:
        return self._encode([f"query: {question}"])[0]

    def _encode(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, normalize_embeddings=True)
        return [[float(value) for value in vector] for vector in vectors]
