"""`boarding-pass tasks generate --split S`: build every task file of a split from its plan.

data/tasks/plans/<split>.yaml is a list of {id, template, params, message} (optionally `family`,
default = the template's name). For each entry: template -> world and message facts; the family
solver runs on the task world under trace() -> gold, gold.rules, required_sections. Deterministic:
the same plan gives byte-identical files. Grader side: may import the rules (and env/law_areas).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from boarding_pass.tasks.case import Case
from boarding_pass.tasks.ruleset import rules_module, trace
from boarding_pass.tasks.schema import Gold, Task
from boarding_pass.tasks.store import PLANS_DIR, TASKS_DIR, save_task, task_files
from boarding_pass.tasks.templates import TEMPLATES, distractors_for

CONSENT = "Yes, please go ahead."  # rung 3: sent once, only if the agent quoted and asked


def plan_path(split: str, root: Path = TASKS_DIR) -> Path:
    return root / PLANS_DIR / f"{split}.yaml"


def read_plan(split: str, root: Path = TASKS_DIR) -> list[dict[str, Any]]:
    entries = yaml.safe_load(plan_path(split, root).read_text(encoding="utf-8")) or []
    ids = [e["id"] for e in entries]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate ids in the {split} plan")
    return entries


# Grey zones: boundaries where the law or the conditions are unclear (or a fact is hard to read), so
# no task may sit there. Values are distances from the boundary, not rules: the rules use facts.yaml.
GREY_KM = (1500, 3500)
GREY_KM_MARGIN = 10
GREY_OWN_CANCEL_DAYS = (13, 15)      # around the 14-day line between GCC 6.4.1 and 6.4.2
GREY_NOTICE_DAYS = (13, 15)          # around the two-week notice rule (Art. 5(1)(c)(i))
GREY_CHANGE_HOURS = (60, 84)         # around the 3-day flight-change fee boundary
GREY_LONG_DELAY_MINUTES = (180, 240)  # 3-4 h arrival delays on flights over 3500 km
GREY_FREE_CORRECTION_MINUTES = (105, 135)  # around the 2-hour free name correction
GREY_LONG_DELAY_REFUND_MINUTES = (290, 310)  # law: at least 5 h; GCC 9.9.2: more than 5 h


def grey_zone_problems(family: str, case: Case) -> list[str]:
    problems = []
    action = case.params.get("action", family)  # missing-info: the action asked for
    for f in case.booked_flights():
        km = f.distance_km
        if any(abs(km - b) <= GREY_KM_MARGIN for b in GREY_KM):
            problems.append(f"{f.route} is {km} km, within {GREY_KM_MARGIN} km of a distance band boundary")
        days = (f.sched_dep - case.clock).total_seconds() / 86400
        if action == "cancel-by-passenger" and GREY_OWN_CANCEL_DAYS[0] <= days <= GREY_OWN_CANCEL_DAYS[1]:
            problems.append(f"{f.route} departs {days:.1f} days after the clock (own-cancellation grey zone)")
        if action == "flight-change" and GREY_CHANGE_HOURS[0] <= days * 24 <= GREY_CHANGE_HOURS[1]:
            problems.append(f"{f.route} departs {days * 24:.0f} h after the clock (change-fee grey zone)")
        if f.cancellation_notice_at is not None:
            notice = (f.sched_dep - f.cancellation_notice_at).total_seconds() / 86400
            if GREY_NOTICE_DAYS[0] <= notice <= GREY_NOTICE_DAYS[1]:
                problems.append(f"{f.route} cancelled {notice:.1f} days ahead (notice grey zone)")
        if f.actual_arr is not None and km > GREY_KM[1]:
            delay = (f.actual_arr - f.sched_arr).total_seconds() / 60
            if GREY_LONG_DELAY_MINUTES[0] <= delay < GREY_LONG_DELAY_MINUTES[1]:
                problems.append(f"{f.route}: {delay:.0f} min arrival delay on a flight over {GREY_KM[1]} km")
    if action == "long-delay-care":
        for f in case.booked_flights():
            moment = f.actual_dep or f.estimated_dep
            delay = (moment - f.sched_dep).total_seconds() / 60 if moment else None
            if delay is not None and GREY_LONG_DELAY_REFUND_MINUTES[0] <= delay <= GREY_LONG_DELAY_REFUND_MINUTES[1]:
                problems.append(f"{f.route}: {delay:.0f} min departure delay (5-hour grey zone)")
    if action == "name" and case.booking is not None:
        since = (case.clock - case.booking.created_at).total_seconds() / 60
        if GREY_FREE_CORRECTION_MINUTES[0] <= since <= GREY_FREE_CORRECTION_MINUTES[1]:
            problems.append(f"booked {since:.0f} min before the clock (free-correction grey zone)")
    return problems


def build_task(entry: dict[str, Any], split: str) -> Task:
    params = json.loads(json.dumps(entry["params"], default=str))  # dates -> text, as in the file
    template = entry["template"]
    family = entry.get("family", template)
    built = TEMPLATES[template](params)
    draft = Task(id=entry["id"], split=split, family=family, template=template, params=params, clock=built.clock,
                 message_facts=built.message_facts, message=entry.get("message", "").strip(),
                 overlay=built.overlay, case_queries=built.case_queries, gold=Gold(outcome="inform"))
    case = Case.from_task(draft)
    if problems := grey_zone_problems(family, case):
        raise ValueError(f"{entry['id']}: " + "; ".join(problems))
    solver = rules_module("families").SOLVERS[family]
    with trace() as tr:
        result = solver(case)
    gold = result.model_copy(update={"rules": tr.rules})
    return draft.model_copy(update={
        "gold": gold, "required_sections": tr.required_sections,
        "distractors": distractors_for(tr.required_sections, built.distractors),
        "followup": CONSENT if gold.outcome == "act" else None})


def generate(split: str, root: Path = TASKS_DIR) -> tuple[list[Path], list[Path]]:
    """Write every task of the plan; remove task files of this split that the plan no longer has.
    Returns (written, removed)."""
    tasks = [build_task(e, split) for e in read_plan(split, root)]
    for t in tasks:
        Task.model_validate(t.model_dump())  # re-validate after model_copy
    written = [save_task(t, root) for t in tasks]
    removed = [p for p in task_files(root, split) if p not in written]
    for p in removed:
        p.unlink()
    return written, removed
