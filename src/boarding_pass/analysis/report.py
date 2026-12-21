"""The run report (report.md), and the paired comparison of two runs."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from boarding_pass.analysis import metrics as m
from boarding_pass.grading.card import WARNINGS


def _fmt(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def _ci(ci: tuple[float | None, float | None] | None) -> str:
    return "n/a" if not ci or ci[0] is None else f"[{ci[0]:.3f}, {ci[1]:.3f}]"


def _seconds(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    parse = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))  # noqa: E731
    return (parse(end) - parse(start)).total_seconds()


def wall_clock_s(meta: dict[str, Any]) -> float | None:
    """Sum of the run's sessions (a resumed run has several); None while a session is open."""
    spans = [_seconds(s.get("started_at"), s.get("ended_at")) for s in meta.get("sessions", [])]
    return None if not spans or None in spans else sum(spans)


def load_run(run_dir: Path) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    from boarding_pass.harness.run import read_trials_parquet  # here: keeps analysis importable alone

    for name in ("config.resolved.yaml", "meta.json", "trials.parquet"):
        if not (run_dir / name).exists():
            raise FileNotFoundError(f"{run_dir / name} not found: not a run directory, or no trial finished yet")
    cfg = yaml.safe_load((run_dir / "config.resolved.yaml").read_text(encoding="utf-8"))
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    return cfg, meta, read_trials_parquet(run_dir / "trials.parquet")


def build_report(run_dir: Path, compare: Path | None = None) -> str:
    cfg, meta, rows = load_run(run_dir)
    seed = cfg.get("bootstrap_seed", 0)
    graded, errors = m.graded(rows), m.infra_errors(rows)
    stats = m.task_stats(rows)
    st = list(stats.values())
    n_max = max((s.n for s in st), default=0)
    lines: list[str] = []
    if errors:
        lines.append(f"**WARNING: {len(errors)} trial(s) ended in an infra error and are left out of every "
                     f"metric (listed at the end). Resume the run to fill them in.**")
        lines.append("")
    lines += [
        f"# Run report: {cfg['name']}",
        "",
        f"Run `{run_dir.name}`. Rung {cfg['rung']}, model `{cfg['model']['name']}` (`{cfg['model']['model']}`), "
        f"prompt `{cfg['prompt']}`, split `{cfg['split']}`.",
        f"Tasks: {len({r['task_id'] for r in rows})}, trials per task: {cfg['trials']}, "
        f"graded trials: {len(graded)}, infra errors: {len(errors)}.",
        "",
        "## Main metrics",
        "",
        "| metric | value | 95% CI (bootstrap over tasks) |",
        "|---|---|---|",
    ]
    correct = sum(s.c for s in st)
    lines.append(f"| success rate | {_fmt(m.success_rate(st))} ({correct}/{len(graded)} trials) | "
                 f"{_ci(m.bootstrap_ci(st, m.success_rate, seed))} |")
    for k in range(1, n_max + 1):
        value, used, left = m.pass_hat_k(st, k)
        note = f"{used} tasks" + (f"; {left} with < {k} graded trials left out" if left else "")
        ci = _ci(m.bootstrap_ci(st, m.pass3, seed)) if k == 3 else ""
        lines.append(f"| pass^{k} | {_fmt(value)} ({note}) | {ci} |")
    valid = sum(s.valid for s in st)
    lines.append(f"| card valid | {_fmt(m.card_valid_rate(st))} ({valid}/{len(graded)} trials) | "
                 f"{_ci(m.bootstrap_ci(st, m.card_valid_rate, seed))} |")

    price = cfg["model"].get("price_eur_per_mtok") or {}
    lines += ["", "## Tokens and time", "", "| measure | value |", "|---|---|"]
    for f in ("prompt_tokens", "completion_tokens", "reasoning_tokens"):
        value, n = m.mean([r[f] for r in graded])
        lines.append(f"| mean {f.replace('_', ' ')} per trial | {_fmt(value, 1)} ({n} trials with counts) |")
    for f, label in (("latency_s", "latency"), ("ttft_s", "time to first token")):
        xs = [r[f] for r in graded if r[f] is not None]
        lines.append(f"| {label} p50 / p95 | {_fmt(m.percentile(xs, 50), 2)} s / {_fmt(m.percentile(xs, 95), 2)} s |")
    wall = wall_clock_s(meta)
    lines.append(f"| wall-clock time of the run | {'n/a' if wall is None else f'{wall:.0f} s'} |")
    eur = m.eur_per_task(rows, price.get("input", 0), price.get("output", 0))
    lines.append(f"| EUR per task | {'n/a (token counts missing)' if eur is None else f'{eur:.4f}'} |")
    lines.append(f"| finish_reason length (cut off) | {sum(r['finish_reason'] == 'length' for r in graded)} |")

    lines += ["", "## Per family", "", "| family | correct trials | pass^3 tasks | card valid |", "|---|---|---|---|"]
    fams: dict[str, list[m.TaskStat]] = defaultdict(list)
    for s in st:
        fams[s.family].append(s)
    for fam, ss in sorted(fams.items()):
        full = [s for s in ss if s.n >= 3]
        p3 = sum(m.pass_hat_k_task(s.n, s.c, 3) for s in full)
        lines.append(f"| {fam} | {sum(s.c for s in ss)}/{sum(s.n for s in ss)} | {p3:g}/{len(full)} | "
                     f"{sum(s.valid for s in ss)}/{sum(s.n for s in ss)} |")

    counts = Counter(w for r in graded for w in (r["format_warnings"] or []))
    lines += ["", "## Format warnings", ""]
    lines += [f"- {code}: {counts[code]} ({WARNINGS[code]})" for code in WARNINGS if counts[code]] or ["none"]

    if compare is not None:
        lines += ["", *compare_lines(run_dir, stats, compare, seed)]
    if errors:
        lines += ["", "## Infra errors (left out of every metric)", ""]
        lines += [f"- {r['task_id']} trial {r['trial']}: {r['infra_error']}" for r in errors]
    return "\n".join(lines) + "\n"


def compare_lines(run_dir: Path, stats: dict[str, m.TaskStat], other: Path, seed: int) -> list[str]:
    _, _, other_rows = load_run(other)
    other_stats = m.task_stats(other_rows)
    lines = [f"## Compared with `{other.name}`", "",
             "Paired bootstrap over the tasks both runs share (difference = this run - the other).", "",
             "| metric | this run | other run | difference | 95% CI | excludes 0 |", "|---|---|---|---|---|---|"]
    for label, stat in (("success rate", m.success_rate), ("pass^3", m.pass3)):
        res = m.paired_bootstrap(stats, other_stats, stat, seed)
        if res is None:
            return lines[:2] + ["No shared tasks."]
        excl = "n/a" if res["excludes_zero"] is None else ("yes" if res["excludes_zero"] else "no")
        diff = "n/a" if res["diff"] is None else f"{res['diff']:+.3f}"
        lines.append(f"| {label} | {_fmt(res['a'])} | {_fmt(res['b'])} | {diff} | {_ci(res['ci'])} | {excl} |")
    lines.append("")
    lines.append(f"Shared tasks: {res['shared_tasks']}.")
    return lines


def write_report(run_dir: Path) -> str:
    text = build_report(run_dir)
    (run_dir / "report.md").write_text(text, encoding="utf-8")
    return text
