"""Score a search setup on a split's tasks, without the agent model.

Only tasks that need a document outside the prompt count: requirements met by the support policy or the
fee sheet are left out (both are always in the prompt), and so are tasks with nothing left. The query is
the customer's message; with rewritten queries, the message and each query are searched and the lists are
merged: by turns, or by adding up points (reciprocal rank fusion, our first attempt).

The company filter keeps, of the three companies' conditions of carriage, only those of the booking's
own company, read from the tickets in the case file (what the agent sees too). The laws are never
filtered: a flight of company hu can fall under UK261.

With defined terms followed, @k means the k best chunks plus the definitions they bring along; tokens@k
is what that costs. Token budgets include the definitions. all@k: the share of tasks with everything found.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from statistics import mean

from boarding_pass.retrieval.chunks import ALWAYS_IN_PROMPT, Chunk
from boarding_pass.retrieval.metrics import meets, recall, recall_at_tokens, reciprocal_rank
from boarding_pass.retrieval.rewrite import fuse, take_turns
from boarding_pass.tasks.casefile import render_case_file
from boarding_pass.tasks.schema import Task

COMPANY_CONDITIONS = ("gcc-hu", "gcc-uk", "gcc-mt")
KS = (5, 10, 20)
BUDGETS = (2000, 4000)
DEPTH = 100  # chunks asked for; the reciprocal rank is 0 beyond this

Keep = Callable[[Chunk], bool]
Search = Callable[[str, int, Keep | None], list[Chunk]]  # (query, k, keep) -> chunks, best first


@dataclass(frozen=True)
class TaskScore:
    task_id: str
    family: str
    required: list[list[str]]
    ranks: list[int | None]  # per requirement: rank of the first chunk that meets it
    scores: dict[str, float]


def searchable(task: Task) -> list[list[str]]:
    return [list(r) for r in task.required_sections if not any(s.split("#")[0] in ALWAYS_IN_PROMPT for s in r)]


def booking_companies(task: Task) -> set[str]:
    """The operating companies on the booking's tickets, from the case file; empty if the lookup is missing
    (for example after a failed verification)."""
    calls = json.loads(render_case_file(task))
    return {t["company"] for c in calls if c["tool"] == "get_booking" for t in c["result"].get("tickets", [])}


def company_filter(companies: set[str]) -> Keep:
    return lambda chunk: not companies or chunk.doc_id not in COMPANY_CONDITIONS or chunk.company in companies


def rank_chunks(search: Search, task: Task, *, by_company: bool, queries: list[str] | None = None,
                merge: str = "turns") -> list[Chunk]:
    """The task's search result: the message alone, or message and rewritten queries merged."""
    keep = company_filter(booking_companies(task)) if by_company else None
    if queries is None:
        return search(task.message, DEPTH, keep)
    lists = [search(q, DEPTH, keep) for q in [task.message, *queries]]
    return take_turns(lists, DEPTH) if merge == "turns" else [c for c, _ in fuse(lists, DEPTH)]


def evaluate(search: Search, tasks: list[Task], *, by_company: bool,
             queries: dict[str, list[str]] | None = None, merge: str = "turns",
             follow: Callable[[list[Chunk]], list[Chunk]] = lambda ranked: ranked) -> list[TaskScore]:
    out = []
    for task in tasks:
        required = searchable(task)
        if not required:
            continue
        ranked = rank_chunks(search, task, by_company=by_company, queries=queries and queries[task.id], merge=merge)
        top = {k: follow(ranked[:k]) for k in KS}
        ranked = follow(ranked)
        scores = {f"recall@{k}": recall(top[k], required) for k in KS}
        scores |= {f"recall@{b}tok": recall_at_tokens(ranked, required, b) for b in BUDGETS}
        scores |= {f"all@{k}": float(scores[f"recall@{k}"] == 1) for k in KS[1:]}
        scores |= {f"tokens@{k}": float(sum(c.n_tokens for c in top[k])) for k in KS[1:]}
        scores["MRR"] = reciprocal_rank(ranked, required)
        ranks = [next((i for i, c in enumerate(ranked, 1) if meets(c, r)), None) for r in required]
        out.append(TaskScore(task.id, task.family, required, ranks, scores))
    return out


def means(scores: list[TaskScore]) -> dict[str, float]:
    """The mean over tasks, so a task with eight requirements counts as much as a task with one."""
    return {name: mean(s.scores[name] for s in scores) for name in scores[0].scores}
