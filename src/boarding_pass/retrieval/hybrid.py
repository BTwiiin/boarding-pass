"""Hybrid search: BM25 and an embedding model answer the same query, their two lists are merged by rank.

BM25 scores and cosine similarities are on different scales, so the scores are not added; reciprocal
rank fusion only looks at the ranks. Both lists count the same: no weight to tune.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from boarding_pass.retrieval.chunks import Chunk
from boarding_pass.retrieval.rewrite import Results, fuse

DEPTH = 100  # chunks taken from each search before merging


class Index(Protocol):
    def search(self, query: str, k: int = 10, keep: Callable[[Chunk], bool] | None = None) -> Results: ...


class HybridIndex:
    def __init__(self, indexes: Sequence[Index]):
        self.indexes = list(indexes)

    def search(self, query: str, k: int = 10, keep: Callable[[Chunk], bool] | None = None) -> Results:
        """The k best chunks with their fusion points, best first."""
        return fuse([[c for c, _ in index.search(query, max(k, DEPTH), keep)] for index in self.indexes], k)
