"""Embedding search: rank chunks by how close their vector is to the query's vector.

An embedding model turns a text into a list of numbers so that texts with a similar meaning get similar
lists. All chunks are embedded once and saved in data/private/index/; a query is embedded when it is
searched. The score is the cosine similarity (vectors have length 1, so it is their dot product). With
~1,300 chunks we compare the query with every one; a vector database would add nothing.

Queries and chunks get the prompts from each model's own configuration, used as published: fixed before
any score was seen, never tuned on dev. The models are read from HF_HOME (default
~/llm-models/huggingface) at a fixed revision. Needs `uv run --group embeddings`.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from boarding_pass.env.layout import REPO_ROOT
from boarding_pass.retrieval.chunks import Chunk

INDEX_DIR = REPO_ROOT / "data" / "private" / "index"
BATCH = 32


@dataclass(frozen=True)
class Embedder:
    name: str
    repo: str
    revision: str


EMBEDDERS = {e.name: e for e in (
    Embedder("qwen3-0.6b", "Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"),
    Embedder("gemma-300m", "google/embeddinggemma-300m", "57c266a740f537b4dc058e1b0cda161fd15afa75"),
)}


def load_model(embedder: Embedder) -> Any:
    """From the local cache only. 32-bit floats: EmbeddingGemma does not work in 16-bit float16."""
    os.environ.setdefault("HF_HOME", str(Path("~/llm-models/huggingface").expanduser()))
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(embedder.repo, revision=embedder.revision, local_files_only=True,
                               model_kwargs={"dtype": "float32"})


def _fingerprint(embedder: Embedder, chunks: Sequence[Chunk]) -> str:
    """Changes with the model revision or any chunk text, so an old index is never reused by mistake."""
    digest = hashlib.sha256(f"{embedder.repo}@{embedder.revision}".encode())
    for c in chunks:
        digest.update(b"\0" + c.text.encode())
    return digest.hexdigest()[:12]


class EmbeddingIndex:
    """`model` needs encode_query(list) and encode_document(list), both returning one row per text."""

    def __init__(self, embedder: Embedder, chunks: Sequence[Chunk], model: Any, index_dir: Path = INDEX_DIR):
        import numpy as np

        self.chunks, self.model = list(chunks), model
        self.build_seconds: float | None = None  # None: read from disk
        path = index_dir / f"{embedder.name}-{_fingerprint(embedder, chunks)}.npy"
        if path.exists():
            self.vectors = np.load(path)
        else:
            t0 = time.perf_counter()
            self.vectors = self._encode(model.encode_document, [c.text for c in self.chunks])
            self.build_seconds = time.perf_counter() - t0
            path.parent.mkdir(parents=True, exist_ok=True)
            np.save(path, self.vectors)

    @staticmethod
    def _encode(encode: Callable[..., Any], texts: list[str]) -> Any:
        import numpy as np

        vectors = np.asarray(encode(texts, batch_size=BATCH, normalize_embeddings=True), dtype=np.float32)
        if not np.isfinite(vectors).all():
            raise ValueError("the embedding model returned NaN or infinite values")
        return vectors

    def search(self, query: str, k: int = 10, keep: Callable[[Chunk], bool] | None = None) -> list[tuple[Chunk, float]]:
        """The k closest chunks with their cosine similarity, best first; ties keep the corpus order."""
        scores = self.vectors @ self._encode(self.model.encode_query, [query])[0]
        allowed = [i for i, c in enumerate(self.chunks) if keep is None or keep(c)]
        best = sorted(allowed, key=lambda i: (-scores[i], i))[:k]
        return [(self.chunks[i], float(scores[i])) for i in best]
