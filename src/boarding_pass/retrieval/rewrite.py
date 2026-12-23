"""The query rewriter and the merging of several result lists.

The agent's model reads the customer's message and the case file and writes 3 to 6 search queries
(prompts/rewriter.md). They are generated once per split and saved in data/private/queries/, under the
hash of the prompt and the model settings, so every search method is scored on the same queries and a
changed prompt can never reuse old ones.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from itertools import zip_longest
from pathlib import Path

import yaml

from boarding_pass.config import CONFIGS_DIR, PROMPTS_DIR, ModelConfig
from boarding_pass.env.layout import REPO_ROOT
from boarding_pass.harness.prompt import load_identity, render_messages
from boarding_pass.llm.client import CallRecord
from boarding_pass.retrieval.chunks import Chunk
from boarding_pass.tasks.schema import Task

PROMPT = PROMPTS_DIR / "rewriter.md"
MODEL = CONFIGS_DIR / "models" / "qwen3.6-35b-a3b-rewriter.yaml"
QUERIES_DIR = REPO_ROOT / "data" / "private" / "queries"
RRF_K = 60  # the constant of the original paper, not tuned

Results = list[tuple[Chunk, float]]


class RewriteError(Exception):
    pass


def load_rewriter(path: Path = MODEL) -> ModelConfig:
    return ModelConfig(**yaml.safe_load(path.read_text(encoding="utf-8")))


def parse_queries(answer: str) -> list[str]:
    """The JSON list in the reply (a code fence around it is fine)."""
    match = re.search(r"\[.*\]", answer, re.DOTALL)
    try:
        queries = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        queries = None
    if not isinstance(queries, list) or not queries or not all(isinstance(q, str) and q.strip() for q in queries):
        raise RewriteError(f"not a JSON list of queries: {answer[:200]!r}")
    return [" ".join(q.split()) for q in queries]


def queries_path(split: str, model: ModelConfig, prompt: Path = PROMPT, folder: Path = QUERIES_DIR) -> Path:
    settings = json.dumps(model.model_dump(mode="json"), sort_keys=True)
    digest = hashlib.sha256(prompt.read_bytes() + settings.encode()).hexdigest()[:12]
    return folder / f"{split}-{digest}.json"


def generate(tasks: Sequence[Task], chat: Callable[[list[dict[str, str]]], CallRecord], path: Path,
             prompt: Path = PROMPT) -> dict[str, dict]:
    """One call per task; written only when every task has valid queries."""
    identity, out = load_identity(), {}
    for task in tasks:
        call = chat(render_messages(prompt, task, identity))
        if call.infra_error:
            raise RewriteError(f"{task.id}: {call.infra_error}")
        try:
            queries = parse_queries(call.answer or "")
        except RewriteError as err:
            raise RewriteError(f"{task.id}: {err}") from None
        out[task.id] = {"message": task.message, "queries": queries, "latency_s": call.latency_s}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def read_queries(path: Path, tasks: Sequence[Task]) -> dict[str, list[str]]:
    if not path.exists():
        raise RewriteError(f"{path} not found: run `boarding-pass retrieval rewrite`")
    saved = json.loads(path.read_text(encoding="utf-8"))
    stale = [t.id for t in tasks if saved.get(t.id, {}).get("message") != t.message]
    if stale:
        raise RewriteError(f"no queries for the current message of {', '.join(stale)}: run the rewriter again")
    return {t.id: saved[t.id]["queries"] for t in tasks}


def take_turns(rankings: Sequence[Sequence[Chunk]], k: int) -> list[Chunk]:
    """The best chunk of every list, then every list's second best, and so on, without duplicates. For lists
    that answer different questions: each question gets its own places at the top."""
    out: dict[str, Chunk] = {}
    for row in zip_longest(*rankings):
        for chunk in row:
            if chunk is not None:
                out.setdefault(chunk.chunk_id, chunk)
    return list(out.values())[:k]


def fuse(rankings: Sequence[Sequence[Chunk]], k: int, *, rrf_k: int = RRF_K) -> Results:
    """Reciprocal rank fusion, for lists that answer the same question: a chunk gets 1 / (60 + rank) from every list it is in, summed up. Only
    ranks count, so lists with different kinds of scores can be merged. Ties: first seen first."""
    points: dict[str, float] = {}
    chunks: dict[str, Chunk] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking, 1):
            chunks.setdefault(chunk.chunk_id, chunk)
            points[chunk.chunk_id] = points.get(chunk.chunk_id, 0.0) + 1 / (rrf_k + rank)
    best = sorted(points, key=lambda c: -points[c])[:k]  # sorted() is stable: ties keep the order seen
    return [(chunks[c], points[c]) for c in best]
