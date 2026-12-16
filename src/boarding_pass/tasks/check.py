"""`boarding-pass tasks check`: every task file is valid, placed right, loads, and cites real sections.

check_tasks() returns one readable line per failure (empty list = all good).
"""

from __future__ import annotations

import re
from collections import defaultdict
from itertools import combinations
from pathlib import Path

import yaml
from pydantic import ValidationError

from boarding_pass.env.layout import TABLES
from boarding_pass.env.world import load_world
from boarding_pass.tasks.ruleset import SECTIONS_PATH, CorpusNotBuilt, check_cites
from boarding_pass.tasks.schema import HELD_OUT_FAMILIES, OVERLAY_MIN_ID, Task
from boarding_pass.tasks.store import TASKS_DIR, load_task_world, read_task, task_files

NEAR_DUPLICATE = 0.6  # word 3-gram Jaccard similarity across splits
STRING_KEYS = {"companies": "company", "airports": "iata", "bookings": "booking_ref"}


def _schema_errors(err: ValidationError) -> list[str]:
    out = []
    for e in err.errors():
        where = ".".join(str(p) for p in e["loc"]) or "task"
        out.append(f"{where}: {e['msg'].removeprefix('Value error, ')}")
    return out


def trigrams(text: str) -> set[tuple[str, str, str]]:
    words = re.findall(r"\w+", text.lower())
    return set(zip(words, words[1:], words[2:]))


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def check_tasks(root: Path = TASKS_DIR, split: str | None = None,
                sections_path: Path = SECTIONS_PATH) -> list[str]:
    failures: list[str] = []
    selected = set(task_files(root, split))
    parsed: list[tuple[Path, Task]] = []  # every valid file in root (cross-split checks use all)
    for path in task_files(root):
        rel = path.relative_to(root)
        report = path in selected
        try:
            task = read_task(path)
        except yaml.YAMLError as err:
            if report:
                failures.append(f"{rel}: not valid YAML: {err}")
            continue
        except ValidationError as err:
            if report:
                failures += [f"{rel}: {line}" for line in _schema_errors(err)]
            continue
        parsed.append((path, task))

    base = load_world()
    base_keys = {table: {r[0] for r in base.execute(f"SELECT {col} FROM {table}").fetchall()}
                 for table, col in STRING_KEYS.items()}

    cited: dict[str, list[str]] = defaultdict(list)  # section ID -> task ids citing it
    for path, task in parsed:
        if path not in selected:
            continue
        rel = path.relative_to(root)
        if path.stem != task.id:
            failures.append(f"{rel}: file name does not match id {task.id}")
        if len(rel.parts) != 2 or rel.parts[0] != task.split:
            failures.append(f"{rel}: split is {task.split} but the file is not in {task.split}/")
        if task.family in HELD_OUT_FAMILIES and task.split != "test":
            failures.append(f"{rel}: family {task.family} is held out and may appear in test only")
        failures += [f"{rel}: {p}" for p in _overlay_problems(task, base_keys)]
        try:
            con = load_task_world(task)
        except Exception as err:  # noqa: BLE001 - any load error is a task failure
            failures.append(f"{rel}: overlay does not load: {err}")
        else:
            failures += [f"{rel}: {p}" for p in _gold_reference_problems(task, con)]
        for req in task.required_sections:
            for sid in req:
                cited[sid].append(task.id)
        for sid in task.distractors:
            cited[sid].append(task.id)

    if cited:
        try:
            for sid in check_cites(list(cited), sections_path):
                failures.append(f"unknown section ID {sid} (cited by {', '.join(sorted(set(cited[sid])))})")
        except CorpusNotBuilt as err:
            failures.append(str(err))

    by_id: dict[str, list[Path]] = defaultdict(list)
    for path, task in parsed:
        by_id[task.id].append(path)
    for task_id, paths in sorted(by_id.items()):
        if len(paths) > 1 and any(p in selected for p in paths):
            splits = sorted({p.relative_to(root).parts[0] for p in paths})
            where = "two splits" if len(splits) > 1 else "two files"
            failures.append(f"task id {task_id} is in {where}: "
                            + ", ".join(str(p.relative_to(root)) for p in paths))

    grams = [(t, trigrams(t.message)) for p, t in parsed if t.message.strip()]
    for (a, ga), (b, gb) in combinations(grams, 2):
        if a.split == b.split or not ({a.id, b.id} & {t.id for p, t in parsed if p in selected}):
            continue
        score = jaccard(ga, gb)
        if score >= NEAR_DUPLICATE:
            failures.append(f"near-duplicate messages across splits: {a.id} and {b.id} "
                            f"(word 3-gram Jaccard {score:.2f})")
    return failures


def _overlay_problems(task: Task, base_keys: dict[str, set]) -> list[str]:
    problems = []
    for table, rows in task.overlay.items():
        key = TABLES[table][0]
        for i, row in enumerate(rows):
            value = row.get(key)
            if table in STRING_KEYS:
                if value in base_keys[table]:
                    problems.append(f"overlay {table}[{i}]: {key} {value} already exists in the base world")
            elif not isinstance(value, int) or value < OVERLAY_MIN_ID:
                problems.append(f"overlay {table}[{i}]: {key} must be an integer >= {OVERLAY_MIN_ID}, got {value!r}")
    return problems


def _gold_reference_problems(task: Task, con) -> list[str]:
    problems = []

    def exists(table: str, column: str, value) -> bool:
        return con.execute(f"SELECT count(*) FROM {table} WHERE {column} = ?", [value]).fetchone()[0] > 0

    for n, action in enumerate(task.gold.actions, start=1):
        args = action.args
        checks = []
        if args.get("booking_ref") is not None:
            checks.append(("bookings", "booking_ref", args["booking_ref"]))
        checks += [("tickets", "ticket_id", t) for t in args.get("ticket_ids", [])]
        if "passenger_id" in args:
            checks.append(("passengers", "passenger_id", args["passenger_id"]))
        for col in ("flight_id", "new_flight_id"):
            if col in args:
                checks.append(("flights", "flight_id", args[col]))
        for table, column, value in checks:
            if not exists(table, column, value):
                problems.append(f"gold action {n} ({action.tool}): {column} {value} does not exist in the task world")
    return problems
