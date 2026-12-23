"""Reranking: a slower model reads the query together with each of the best 50 chunks and sorts them again.

An embedding model turns query and chunk into vectors separately; a reranker reads both at once, so it can
judge whether this chunk answers this query. That is too slow for the whole corpus, so it only re-sorts
what the first search found and can never add a chunk. Chunks after the 50th keep their order.

The rewritten queries are reranked one by one, each list against its own query, before they take turns.
The models run with the prompt from their own configuration, at a fixed revision, from the local cache.
Scores are saved in data/private/index/, so a repeated evaluation does not compute them again.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from boarding_pass.retrieval.chunks import Chunk
from boarding_pass.retrieval.embeddings import INDEX_DIR
from boarding_pass.retrieval.hybrid import Index
from boarding_pass.retrieval.rewrite import Results

DEPTH = 50  # chunks per query that are read again; fixed before scoring
BATCH = 16


@dataclass(frozen=True)
class Reranker:
    name: str
    repo: str
    revision: str


RERANKERS = {r.name: r for r in (
    Reranker("bge-v2-m3", "BAAI/bge-reranker-v2-m3", "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"),
    Reranker("qwen3-reranker-0.6b", "Qwen/Qwen3-Reranker-0.6B", "e61197ed45024b0ed8a2d74b80b4d909f1255473"),
)}


def load_reranker(reranker: Reranker, dtype: str = "float16") -> Any:
    """Raw scores (no sigmoid): squeezed into 0-1, high scores would all become 1.0 and tie."""
    os.environ.setdefault("HF_HOME", str(Path("~/llm-models/huggingface").expanduser()))
    import torch
    from sentence_transformers import CrossEncoder

    return CrossEncoder(reranker.repo, revision=reranker.revision, local_files_only=True,
                        model_kwargs={"dtype": dtype}, activation_fn=torch.nn.Identity())


class RerankedIndex:
    """`model` needs predict(list of (query, text) pairs), returning one score per pair."""

    def __init__(self, index: Index, reranker: Reranker, model: Any, folder: Path = INDEX_DIR, depth: int = DEPTH):
        self.index, self.model, self.depth = index, model, depth
        self.key = f"{reranker.repo}@{reranker.revision}"
        self.path = folder / f"rerank-{reranker.name}.json"
        self.scores: dict[str, float] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def _score(self, query: str, chunks: list[Chunk]) -> list[float]:
        keys = [hashlib.sha256("\0".join((self.key, query, c.text)).encode()).hexdigest()[:24] for c in chunks]
        new = [(key, c) for key, c in zip(keys, chunks, strict=True) if key not in self.scores]
        if new:
            values = [float(v) for v in self.model.predict([(query, c.text) for _, c in new], batch_size=BATCH)]
            if any(v != v or abs(v) == float("inf") for v in values):
                raise ValueError("the reranker returned NaN or infinite scores")
            self.scores |= {key: v for (key, _), v in zip(new, values, strict=True)}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.scores))
        return [self.scores[key] for key in keys]

    def search(self, query: str, k: int = 10, keep: Callable[[Chunk], bool] | None = None) -> Results:
        """The first search's best chunks, the top `depth` of them sorted by the reranker's score. Ties keep the
        first search's order. Chunks behind them get no score of their own (-inf)."""
        found = [c for c, _ in self.index.search(query, max(k, self.depth), keep)]
        head, tail = found[:self.depth], found[self.depth:]
        scores = self._score(query, head)
        best = sorted(range(len(head)), key=lambda i: (-scores[i], i))
        return ([(head[i], scores[i]) for i in best] + [(c, float("-inf")) for c in tail])[:k]
