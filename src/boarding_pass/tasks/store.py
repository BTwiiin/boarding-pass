"""Reading and writing task files, and building a task's world (base world + overlay)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import yaml

from boarding_pass.env.layout import REPO_ROOT, TABLES
from boarding_pass.env.world import load_world
from boarding_pass.tasks.schema import Task

TASKS_DIR = REPO_ROOT / "data" / "tasks"
SPLITS = ("dev", "test", "train")


# --- overlay ----------------------------------------------------------------------------------------

def sql_literal(value: Any) -> str:
    """A safe SQL literal for one overlay value. Strings are single-quoted with quotes doubled
    (DuckDB does not treat backslashes as escapes in standard strings)."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)):
        d = Decimal(repr(value)) if isinstance(value, float) else value
        if not d.is_finite():
            raise ValueError(f"not a finite number: {value!r}")
        return str(d)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ValueError(f"overlay timestamps are naive UTC, got {value!r}")
        return f"TIMESTAMP '{value.isoformat(sep=' ')}'"
    if isinstance(value, date):
        return f"DATE '{value.isoformat()}'"
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL character in an overlay string")
        return "'" + value.replace("'", "''") + "'"
    raise ValueError(f"unsupported overlay value {value!r} ({type(value).__name__})")


def overlay_sql(overlay: dict[str, list[dict[str, Any]]]) -> str:
    """INSERT statements for the overlay rows, tables in the foreign-key order of TABLES. Table and
    column names come only from TABLES; values go through sql_literal."""
    unknown = sorted(set(overlay) - set(TABLES))
    if unknown:
        raise ValueError(f"unknown overlay table(s): {', '.join(unknown)}")
    statements = []
    for table, columns in TABLES.items():
        for row in overlay.get(table, []):
            bad = sorted(set(row) - set(columns))
            if bad:
                raise ValueError(f"{table}: unknown column(s) {', '.join(bad)}")
            cols = [c for c in columns if c in row]
            statements.append(
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(sql_literal(row[c]) for c in cols)});")
    return "\n".join(statements)


def load_task_world(task: Task) -> duckdb.DuckDBPyConnection:
    return load_world(overlay_sql(task.overlay))


# --- files ------------------------------------------------------------------------------------------

def task_path(task: Task, root: Path = TASKS_DIR) -> Path:
    return root / task.split / f"{task.id}.yaml"


PLANS_DIR = "plans"  # data/tasks/plans/<split>.yaml: generator input, not task files


def task_files(root: Path = TASKS_DIR, split: str | None = None) -> list[Path]:
    """Every *.yaml under root (recursive, except root/plans/), sorted; with split, only those in
    root/<split>/."""
    base = root / split if split else root
    if not base.exists():
        return []
    return sorted(p for p in base.rglob("*.yaml") if p.relative_to(root).parts[0] != PLANS_DIR)


def read_task(path: Path) -> Task:
    return Task.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_tasks(split: str | None = None, root: Path = TASKS_DIR) -> list[Task]:
    """All tasks (of one split), sorted by id. Raises on the first invalid file: run `tasks check`."""
    return sorted((read_task(p) for p in task_files(root, split)), key=lambda t: t.id)


def dump_task(task: Task) -> str:
    """YAML with the model's key order, block style, unicode kept: readable, stable diffs."""
    data = task.model_dump(mode="json")
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False, width=100)


def save_task(task: Task, root: Path = TASKS_DIR) -> Path:
    path = task_path(task, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_task(task), encoding="utf-8")
    return path
