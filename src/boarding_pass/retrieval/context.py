"""The sections a RAG run puts into the prompt: searched once per split, saved, then read by the harness.

`boarding-pass retrieval fetch` writes data/private/retrieved/<split>-<setup hash>.json: for every task the
K best chunks plus the definitions they bring along, in order. An experiment names that file in
`retrieved`. So all trials of a task see the same sections, and a run needs no embedding model.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from pathlib import Path

from boarding_pass.env.layout import REPO_ROOT
from boarding_pass.retrieval.chunks import Chunk
from boarding_pass.retrieval.evaluate import Search, rank_chunks
from boarding_pass.tasks.schema import Task

RETRIEVED_DIR = REPO_ROOT / "data" / "private" / "retrieved"
K = 20


class RetrievedError(Exception):
    pass


def fetch(search: Search, tasks: Sequence[Task], queries: dict[str, list[str]],
          follow: Callable[[list[Chunk]], list[Chunk]], k: int = K) -> dict[str, list[Chunk]]:
    return {t.id: follow(rank_chunks(search, t, by_company=True, queries=queries[t.id])[:k]) for t in tasks}


def save(found: dict[str, list[Chunk]], tasks: Sequence[Task], setup: dict, split: str,
         folder: Path = RETRIEVED_DIR) -> Path:
    """The file name changes with the setup and with every retrieved text."""
    rows = {t.id: {"message": t.message, "chunks": [{"id": c.chunk_id, "text": c.text, "n_tokens": c.n_tokens}
                                                   for c in found[t.id]]} for t in tasks}
    text = json.dumps({"setup": setup, "tasks": rows}, ensure_ascii=False, indent=1)
    path = folder / f"{split}-{hashlib.sha256(text.encode()).hexdigest()[:8]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def read_retrieved(path: Path, tasks: Sequence[Task]) -> dict[str, str]:
    """Per task the text for the prompt: every chunk with its header line, best first."""
    if not path.exists():
        raise RetrievedError(f"{path} not found: run `boarding-pass retrieval fetch`")
    rows = json.loads(path.read_text(encoding="utf-8"))["tasks"]
    stale = [t.id for t in tasks if rows.get(t.id, {}).get("message") != t.message]
    if stale:
        raise RetrievedError(f"{path.name}: nothing retrieved for the current message of {', '.join(stale)}")
    return {t.id: "\n\n".join(c["text"] for c in rows[t.id]["chunks"]) for t in tasks}
