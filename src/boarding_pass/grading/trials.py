"""Grading a file of trials (JSONL) and the short text report of `boarding-pass grade`."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from boarding_pass.grading.card import WARNINGS
from boarding_pass.grading.grade import Grade, grade_reply
from boarding_pass.tasks.schema import Task
from boarding_pass.tasks.store import TASKS_DIR, load_tasks


class TrialsError(Exception):
    """The trials file cannot be graded: a bad line or an unknown task id."""


def read_trials(path: Path) -> list[dict]:
    """Lines {"task_id": "dev-0001", "trial": 1, "reply": "..."}; "trial" may be missing or null.
    Blank lines are skipped. Raises TrialsError naming the line of the first bad one."""
    trials = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as err:
            raise TrialsError(f"{path}:{n}: not valid JSON ({err.msg})") from None
        if not isinstance(data, dict) or not isinstance(data.get("task_id"), str) \
                or not isinstance(data.get("reply"), str):
            raise TrialsError(f"{path}:{n}: needs a string 'task_id' and a string 'reply'")
        if data.get("trial") is not None and not isinstance(data["trial"], int):
            raise TrialsError(f"{path}:{n}: 'trial' must be an integer")
        data["line"] = n
        trials.append(data)
    return trials


def grade_trials(path: Path, split: str | None = None, root: Path = TASKS_DIR) -> list[Grade]:
    """Grade every trial of the file against the tasks of `split` (all splits if None). Every task id
    is checked before any grading: an unknown one raises TrialsError."""
    tasks: dict[str, Task] = {t.id: t for t in load_tasks(split, root)}
    trials = read_trials(path)
    unknown = [f"line {t['line']}: {t['task_id']}" for t in trials if t["task_id"] not in tasks]
    if unknown:
        where = f"split '{split}'" if split else "any split"
        raise TrialsError(f"unknown task id(s), not in {where} under {root}: " + "; ".join(unknown))
    return [grade_reply(tasks[t["task_id"]], t["reply"], trial=t.get("trial")) for t in trials]


def report(grades: list[Grade]) -> list[str]:
    """Per trial one line, then totals overall and per family, then format-warning counts."""
    lines = []
    for g in grades:
        trial = "-" if g.trial is None else str(g.trial)
        lines.append(f"{g.task_id}  trial {trial:>2}  {'yes' if g.resolution_correct else 'NO '}  {g.reason()}")
    n = len(grades)
    lines.append("")
    lines.append(f"card valid           {sum(g.card_valid for g in grades)}/{n}")
    lines.append(f"resolution correct   {sum(g.resolution_correct for g in grades)}/{n}")
    by_family: dict[str, list[Grade]] = defaultdict(list)
    for g in grades:
        by_family[g.family].append(g)
    if by_family:
        lines.append("")
        lines.append(f"{'family':<26} {'card valid':>10} {'correct':>9}")
        for family, gs in sorted(by_family.items()):
            valid = f"{sum(g.card_valid for g in gs)}/{len(gs)}"
            correct = f"{sum(g.resolution_correct for g in gs)}/{len(gs)}"
            lines.append(f"{family:<26} {valid:>10} {correct:>9}")
    counts = Counter(w for g in grades for w in g.format_warnings)
    lines.append("")
    lines.append("format warnings" + ("" if counts else ": none"))
    for code in WARNINGS:
        if counts[code]:
            lines.append(f"  {code:<16} {counts[code]:>4}  {WARNINGS[code]}")
    return lines


def write_grades(grades: list[Grade], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(g.model_dump_json() + "\n" for g in grades), encoding="utf-8")
