"""The rung 0-2 runner: one request per trial, graded with grade_reply, written as it goes.

Run directory runs/<YYYY-MM-DD>-<experiment>-<config hash>/:
  config.resolved.yaml   the resolved config (the hash covers exactly this)
  meta.json              git commit + dirty flag, input hashes, server models, versions, sessions
  calls.jsonl            one line per call: request (real names included), reply, timings
  trials.jsonl           one line per finished trial, appended as it finishes (the crash-safe log)
  trials.parquet         the same rows as a table (last row per task and trial), rewritten each trial
  report.md              the report (analysis/report.py)
Nothing here holds identity values except calls.jsonl, which has the real prompts; runs/ is git-ignored.
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import duckdb
import openai
import yaml

from boarding_pass.config import ExperimentConfig, ModelConfig, dump_config
from boarding_pass.env.layout import REPO_ROOT
from boarding_pass.grading.grade import Grade, grade_reply
from boarding_pass.harness.prompt import IDENTITY_PATH, SECTIONS_PATH, load_identity, render_messages
from boarding_pass.llm.client import CallRecord, LLMClient
from boarding_pass.retrieval.context import RETRIEVED_DIR, RetrievedError, read_retrieved
from boarding_pass.tasks.schema import Task
from boarding_pass.tasks.store import TASKS_DIR, load_tasks

RUNS_DIR = REPO_ROOT / "runs"
MANIFEST_PATH = REPO_ROOT / "data" / "corpus_manifest.csv"

# trials.parquet columns, in order. Grade fields are null for an infra-error trial (nothing graded).
TRIAL_COLUMNS: dict[str, str] = {
    "task_id": "VARCHAR", "family": "VARCHAR", "outcome": "VARCHAR", "trial": "INTEGER",
    "resolution_correct": "BOOLEAN", "card_valid": "BOOLEAN", "actions_match": "BOOLEAN", "text_ok": "BOOLEAN",
    "ask_for_ok": "BOOLEAN", "missing": "VARCHAR[]", "extra": "VARCHAR[]", "arg_diffs": "VARCHAR[]",
    "text_missing": "VARCHAR[]", "card_errors": "VARCHAR[]", "format_warnings": "VARCHAR[]",
    "prompt_tokens": "INTEGER", "completion_tokens": "INTEGER", "reasoning_tokens": "INTEGER",
    "ttft_s": "DOUBLE", "latency_s": "DOUBLE", "finish_reason": "VARCHAR", "attempts": "INTEGER",
    "infra_error": "VARCHAR", "started_at": "VARCHAR", "ended_at": "VARCHAR",
}
GRADE_FIELDS = [f for f in Grade.model_fields if f not in ("task_id", "trial", "family", "outcome")]


class RunError(Exception):
    pass


# --- inputs -----------------------------------------------------------------------------------------

def select_tasks(cfg: ExperimentConfig, root: Path = TASKS_DIR) -> list[Task]:
    tasks = load_tasks(cfg.split, root)
    if not tasks:
        raise RunError(f"no tasks in split '{cfg.split}' under {root}")
    if cfg.task_ids is not None:
        by_id = {t.id: t for t in tasks}
        unknown = [i for i in cfg.task_ids if i not in by_id]
        if unknown:
            raise RunError(f"task_ids not in split '{cfg.split}': {', '.join(unknown)}")
        tasks = [by_id[i] for i in sorted(set(cfg.task_ids))]
    return tasks[: cfg.limit] if cfg.limit else tasks


def render_all(cfg: ExperimentConfig, tasks: list[Task], identity: dict[str, str],
               sections_path: Path = SECTIONS_PATH) -> dict[str, list[dict[str, str]]]:
    """The messages of every task, with the retrieved sections if the experiment names a file of them."""
    try:
        found = read_retrieved(RETRIEVED_DIR / cfg.retrieved, tasks) if cfg.retrieved else {}
    except RetrievedError as err:
        raise RunError(str(err)) from None
    return {t.id: render_messages(cfg.prompt_path, t, identity, sections_path=sections_path,
                                  retrieved=found.get(t.id)) for t in tasks}


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _git(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- rows and files -----------------------------------------------------------------------------------

def trial_row(task: Task, trial: int, call: CallRecord, grade: Grade | None) -> dict[str, Any]:
    row: dict[str, Any] = {"task_id": task.id, "family": task.family, "outcome": task.gold.outcome, "trial": trial}
    g = grade.model_dump() if grade else {}
    row.update({f: g.get(f) for f in GRADE_FIELDS})
    for f in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "ttft_s", "latency_s", "finish_reason",
              "attempts", "infra_error", "started_at", "ended_at"):
        row[f] = getattr(call, f)
    return row


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def latest_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last row per (task_id, trial), sorted by task and trial (a resumed trial replaces its
    infra-error row)."""
    last = {(r["task_id"], r["trial"]): r for r in rows}
    return [last[k] for k in sorted(last)]


def write_parquet(rows: list[dict[str, Any]], path: Path) -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE trials (" + ", ".join(f"{c} {t}" for c, t in TRIAL_COLUMNS.items()) + ")")
    if rows:
        con.executemany(f"INSERT INTO trials VALUES ({', '.join('?' * len(TRIAL_COLUMNS))})",
                        [[r.get(c) for c in TRIAL_COLUMNS] for r in rows])
    tmp = path.with_suffix(".parquet.tmp")
    quoted = str(tmp).replace("'", "''")
    con.execute(f"COPY trials TO '{quoted}' (FORMAT parquet)")
    con.close()
    tmp.replace(path)


def read_trials_parquet(path: Path) -> list[dict[str, Any]]:
    con = duckdb.connect()
    cur = con.execute("SELECT * FROM read_parquet(?) ORDER BY task_id, trial", [str(path)])
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


# --- the run ------------------------------------------------------------------------------------------

def run_dir_for(cfg: ExperimentConfig, runs_dir: Path, today: date | None = None) -> Path:
    return runs_dir / f"{(today or date.today()).isoformat()}-{cfg.name}-{cfg.config_hash()}"


def _open_run_dir(cfg: ExperimentConfig, runs_dir: Path, resume: Path | None) -> Path:
    if resume is None:
        run_dir = run_dir_for(cfg, runs_dir)
        if run_dir.exists():
            raise RunError(f"{run_dir} exists: pass --resume {run_dir} to continue it, or remove it")
        run_dir.mkdir(parents=True)
        (run_dir / "config.resolved.yaml").write_text(dump_config(cfg), encoding="utf-8")
        return run_dir
    saved_path = resume / "config.resolved.yaml"
    if not saved_path.exists():
        raise RunError(f"--resume: {saved_path} not found")
    saved = yaml.safe_load(saved_path.read_text(encoding="utf-8"))
    current = cfg.model_dump(mode="json")
    if saved != current:
        diff = sorted(k for k in set(saved) | set(current) if saved.get(k) != current.get(k))
        raise RunError(f"--resume: the resolved config differs from the one in {resume} (keys: {', '.join(diff)})")
    return resume


def run_experiment(
    cfg: ExperimentConfig, overrides: list[str] = (), *, runs_dir: Path = RUNS_DIR, resume: Path | None = None,
    identity_path: Path = IDENTITY_PATH, tasks_root: Path = TASKS_DIR, sections_path: Path = SECTIONS_PATH,
    client_factory: Callable[[ModelConfig], LLMClient] = LLMClient, out: Callable[[str], None] = print,
) -> Path:
    """Run (or resume) an experiment; returns the run directory. Every prompt is rendered, and the
    identity file read, before the first model call."""
    tasks = select_tasks(cfg, tasks_root)
    identity = load_identity(identity_path)
    prompts = render_all(cfg, tasks, identity, sections_path)
    prompt_sha = sha256_file(cfg.prompt_path)

    run_dir = _open_run_dir(cfg, runs_dir, resume)
    meta_path = run_dir / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    if meta.get("prompt_sha256") not in (None, prompt_sha):
        raise RunError(f"--resume: the prompt template {cfg.prompt} changed since the run started")
    client = client_factory(cfg.model)
    session = {"started_at": _now(), "ended_at": None, "overrides": list(overrides)}
    dirty = _git("status", "--porcelain")
    meta.update({
        "experiment": cfg.name, "rung": cfg.rung, "config_hash": cfg.config_hash(),
        "git_commit": _git("rev-parse", "HEAD"), "git_dirty": None if dirty is None else bool(dirty),
        "corpus_manifest_sha256": sha256_file(MANIFEST_PATH), "sections_sha256": sha256_file(sections_path),
        "prompt_sha256": prompt_sha, "server_models": client.list_models(),
        "versions": {"python": platform.python_version(), "openai": openai.__version__, "duckdb": duckdb.__version__},
    })
    if cfg.retrieved:
        meta["retrieved_sha256"] = sha256_file(RETRIEVED_DIR / cfg.retrieved)
    meta.setdefault("started_at", session["started_at"])
    meta.setdefault("sessions", []).append(session)
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    trials_log, calls_log = run_dir / "trials.jsonl", run_dir / "calls.jsonl"
    done = {(r["task_id"], r["trial"]) for r in latest_rows(read_jsonl(trials_log)) if r["infra_error"] is None}
    jobs = [(t, n) for t in tasks for n in range(1, cfg.trials + 1) if (t.id, n) not in done]
    if done:
        out(f"resuming {run_dir}: {len(done)} trial(s) done, {len(jobs)} to run")
    lock = threading.Lock()

    def finish(task: Task, trial: int, call: CallRecord) -> None:
        grade = None if call.infra_error else grade_reply(task, call.answer or "", trial=trial)
        row = trial_row(task, trial, call, grade)
        with lock:
            with calls_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"task_id": task.id, "trial": trial, **call.model_dump(mode="json")},
                                   ensure_ascii=False) + "\n")
            with trials_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            write_parquet(latest_rows(read_jsonl(trials_log)), run_dir / "trials.parquet")
            out(progress_line(row))

    if cfg.concurrency == 1:
        for task, trial in jobs:
            finish(task, trial, client.chat(prompts[task.id]))
    else:
        with ThreadPoolExecutor(max_workers=cfg.concurrency) as pool:
            futures = {pool.submit(client.chat, prompts[t.id]): (t, n) for t, n in jobs}
            for fut in as_completed(futures):
                finish(*futures[fut], fut.result())

    write_parquet(latest_rows(read_jsonl(trials_log)), run_dir / "trials.parquet")
    session["ended_at"] = meta["ended_at"] = _now()
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return run_dir


def progress_line(row: dict[str, Any]) -> str:
    if row["infra_error"]:
        verdict = "INFRA"
    else:
        verdict = "yes" if row["resolution_correct"] else "NO"
    secs = f"{row['latency_s']:.1f}s" if row["latency_s"] is not None else "-"
    p, c = row["prompt_tokens"], row["completion_tokens"]
    tokens = f"{p if p is not None else '?'}+{c if c is not None else '?'} tok"
    extra = f"  {row['infra_error']}" if row["infra_error"] else ""
    length = "  (cut off: length)" if row["finish_reason"] == "length" else ""
    return f"{row['task_id']}  trial {row['trial']}  {verdict:<5}  {secs:>7}  {tokens}{length}{extra}"
