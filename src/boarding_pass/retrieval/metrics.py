"""Did the search find what a task needs? Hit rule, recall, reciprocal rank.

`required` is a task's list of requirements; each is a list of interchangeable section IDs, so finding
any one of them is enough. `ranked` is the search result, best first.
"""

from __future__ import annotations

from collections.abc import Sequence

from boarding_pass.retrieval.chunks import Chunk


def is_hit(chunk: Chunk, section_id: str) -> bool:
    """The chunk contains the whole section; if the section is too long for one chunk, more than half
    of the chunk's text comes from it."""
    for span in chunk.spans:
        if span.section_id == section_id:
            if span.section_fits:
                return span.whole
            return span.chars > sum(s.chars for s in chunk.spans) / 2
    return False


def meets(chunk: Chunk, requirement: Sequence[str]) -> bool:
    return any(is_hit(chunk, section_id) for section_id in requirement)


def recall(chunks: Sequence[Chunk], required: Sequence[Sequence[str]]) -> float:
    """The share of requirements met by at least one of the chunks."""
    if not required:
        raise ValueError("recall is not defined for a task without requirements")
    return sum(any(meets(c, r) for c in chunks) for r in required) / len(required)


def recall_at_k(ranked: Sequence[Chunk], required: Sequence[Sequence[str]], k: int) -> float:
    """Recall of the first k chunks."""
    return recall(ranked[:k], required)


def within_tokens(ranked: Sequence[Chunk], budget: int) -> list[Chunk]:
    """The best chunks that fit into `budget` tokens, stopping at the first that does not."""
    taken, used = [], 0
    for chunk in ranked:
        used += chunk.n_tokens
        if used > budget:
            break
        taken.append(chunk)
    return taken


def recall_at_tokens(ranked: Sequence[Chunk], required: Sequence[Sequence[str]], budget: int) -> float:
    """Recall of the chunks that fit into a token budget. Compares chunkings fairly: 10 large chunks hold
    several times more text than 10 small ones."""
    return recall(within_tokens(ranked, budget), required)


def reciprocal_rank(ranked: Sequence[Chunk], required: Sequence[Sequence[str]]) -> float:
    """1 / rank of the first chunk that meets any requirement; 0 if none does. Its mean over tasks is MRR."""
    for rank, chunk in enumerate(ranked, 1):
        if any(meets(chunk, r) for r in required):
            return 1 / rank
    return 0.0
