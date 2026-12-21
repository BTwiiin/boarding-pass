"""Run metrics (definitions settled by the user; docs/harness.md).

Input: trial rows (trials.parquet). Infra-error trials (infra_error not null) are left out of every
metric; the rest are "graded".
- success rate = correct trials / graded trials
- pass^k (k = 1..n) = mean over tasks of C(c, k) / C(n, k), n graded and c correct trials of the task
  (the tau-bench estimator); a task with fewer than k graded trials is left out of pass^k
- card valid = valid cards / graded trials
- 95% percentile bootstrap over TASKS (all trials of a task stay together), 10,000 resamples, fixed
  seed; the paired version resamples the tasks two runs share and gives the difference.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from math import comb
from typing import Any

N_RESAMPLES = 10_000


@dataclass(frozen=True)
class TaskStat:
    task_id: str
    family: str
    n: int  # graded trials
    c: int  # correct trials
    valid: int  # trials with a valid card


def graded(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("infra_error") is None]


def infra_errors(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("infra_error") is not None]


def task_stats(rows: Sequence[dict[str, Any]]) -> dict[str, TaskStat]:
    """Per task, over its graded trials. A task whose trials all failed on infra is absent."""
    acc: dict[str, list] = {}
    for r in graded(rows):
        a = acc.setdefault(r["task_id"], [r["family"], 0, 0, 0])
        a[1] += 1
        a[2] += bool(r["resolution_correct"])
        a[3] += bool(r["card_valid"])
    return {tid: TaskStat(tid, f, n, c, v) for tid, (f, n, c, v) in sorted(acc.items())}


def success_rate(stats: Sequence[TaskStat]) -> float | None:
    n = sum(s.n for s in stats)
    return sum(s.c for s in stats) / n if n else None


def card_valid_rate(stats: Sequence[TaskStat]) -> float | None:
    n = sum(s.n for s in stats)
    return sum(s.valid for s in stats) / n if n else None


def pass_hat_k_task(n: int, c: int, k: int) -> float:
    return comb(c, k) / comb(n, k)


def pass_hat_k(stats: Sequence[TaskStat], k: int) -> tuple[float | None, int, int]:
    """(pass^k, tasks used, tasks left out for having fewer than k graded trials)."""
    used = [s for s in stats if s.n >= k]
    value = sum(pass_hat_k_task(s.n, s.c, k) for s in used) / len(used) if used else None
    return value, len(used), len(stats) - len(used)


def pass3(stats: Sequence[TaskStat]) -> float | None:
    return pass_hat_k(stats, 3)[0]


def percentile(values: Sequence[float], q: float) -> float | None:
    """The q-th percentile (0-100) with linear interpolation between closest ranks."""
    if not values:
        return None
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


Statistic = Callable[[Sequence[TaskStat]], float | None]


def bootstrap_ci(stats: Sequence[TaskStat], statistic: Statistic, seed: int = 0,
                 n_resamples: int = N_RESAMPLES) -> tuple[float, float] | None:
    """95% percentile interval: resample the tasks with replacement (each keeps all its trials)."""
    if not stats:
        return None
    rng = random.Random(seed)
    values = []
    for _ in range(n_resamples):
        v = statistic(rng.choices(stats, k=len(stats)))
        if v is not None:
            values.append(v)
    if not values:
        return None
    return percentile(values, 2.5), percentile(values, 97.5)


def paired_bootstrap(a: dict[str, TaskStat], b: dict[str, TaskStat], statistic: Statistic, seed: int = 0,
                     n_resamples: int = N_RESAMPLES) -> dict[str, Any] | None:
    """Difference statistic(a) - statistic(b) over the tasks both runs share, with a 95% interval from
    resampling those tasks (the same resampled tasks for both runs)."""
    shared = sorted(set(a) & set(b))
    if not shared:
        return None
    sa, sb = [a[t] for t in shared], [b[t] for t in shared]
    va, vb = statistic(sa), statistic(sb)
    diff = None if va is None or vb is None else va - vb
    rng = random.Random(seed)
    idx = range(len(shared))
    diffs = []
    for _ in range(n_resamples):
        pick = rng.choices(idx, k=len(shared))
        x, y = statistic([sa[i] for i in pick]), statistic([sb[i] for i in pick])
        if x is not None and y is not None:
            diffs.append(x - y)
    lo, hi = (percentile(diffs, 2.5), percentile(diffs, 97.5)) if diffs else (None, None)
    return {"shared_tasks": len(shared), "a": va, "b": vb, "diff": diff, "ci": (lo, hi),
            "excludes_zero": None if lo is None else (lo > 0 or hi < 0)}


def mean(values: Sequence[float | None]) -> tuple[float | None, int]:
    """Mean of the non-null values, and how many there were."""
    xs = [v for v in values if v is not None]
    return (sum(xs) / len(xs) if xs else None), len(xs)


def eur_per_task(rows: Sequence[dict[str, Any]], price_in: float, price_out: float) -> float | None:
    """Mean over tasks of the task's summed (prompt x input price + completion x output price) / 1e6,
    graded trials only. 0 for a free model; None if a paid model's trial has no token counts."""
    if price_in == 0 and price_out == 0:
        return 0.0
    per_task: dict[str, float] = {}
    for r in graded(rows):
        if r["prompt_tokens"] is None or r["completion_tokens"] is None:
            return None
        cost = (r["prompt_tokens"] * price_in + r["completion_tokens"] * price_out) / 1e6
        per_task[r["task_id"]] = per_task.get(r["task_id"], 0.0) + cost
    return sum(per_task.values()) / len(per_task) if per_task else None
