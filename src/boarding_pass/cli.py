"""Command-line entry point: `boarding-pass <group> <command>`. Run it from the repo root."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from boarding_pass.corpus import manifest

DEFAULT_MANIFEST = Path("data/corpus_manifest.csv")
DEFAULT_RAW_DIR = Path("data/private/raw")
DEFAULT_OUT_DIR = Path("data/private")
DEFAULT_SEED_DIR = Path("data/seed")
DEFAULT_TASKS_DIR = Path("data/tasks")


def _corpus_freeze(args: argparse.Namespace) -> int:
    try:
        result = manifest.freeze(args.manifest, args.raw_dir, only=set(args.doc) if args.doc else None)
    except manifest.ManifestError as err:
        print("freeze failed; manifest left unchanged:", file=sys.stderr)
        for problem in err.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    for doc_id in result.newly_frozen:
        print(f"frozen   {doc_id}")
    for doc_id in result.already_frozen:
        print(f"ok       {doc_id} (hash matches)")
    for warning in result.warnings:
        print(f"warning  {warning}")
    return 0


def _corpus_build(args: argparse.Namespace) -> int:
    from boarding_pass.corpus.build import build  # imported here: pulls in pdfplumber and duckdb

    try:
        result = build(args.manifest, args.raw_dir, args.out_dir, only=set(args.doc) if args.doc else None)
    except manifest.ManifestError as err:
        print("build refused; inputs are not frozen or not valid:", file=sys.stderr)
        for problem in err.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(f"built    {', '.join(result.built) or 'nothing'}")
    if result.skipped:
        print(f"skipped  {', '.join(result.skipped)} (no parser yet)")
    print(f"report   {result.report_path}")
    for failure in result.failures:
        print(f"FAIL     {failure}", file=sys.stderr)
    return 1 if result.failures else 0


def _env_seed(args: argparse.Namespace) -> int:
    from boarding_pass.env.seed import generate  # imported here: pulls in faker

    counts = generate(args.out_dir)
    for table, n in counts.items():
        print(f"{table.ljust(22)} {n:>5} rows")
    print(f"written  {args.out_dir}")
    return 0


def _env_check(args: argparse.Namespace) -> int:
    from boarding_pass.env import checks
    from boarding_pass.env.world import load_world

    con = load_world(seed_dir=args.seed_dir)
    cov = checks.coverage(con)
    for line in checks.coverage_report(con, cov):
        print(line)
    problems = checks.invariant_problems(con)
    missing = checks.missing_coverage(con, cov)
    for problem in problems:
        print(f"FAIL     {problem}", file=sys.stderr)
    for gap in missing:
        print(f"FAIL     coverage: {gap}", file=sys.stderr)
    print("Result: " + ("FAIL" if problems or missing else "PASS"))
    return 1 if problems or missing else 0


def _tasks_check(args: argparse.Namespace) -> int:
    from boarding_pass.tasks.check import check_tasks

    failures = check_tasks(args.root, args.split)
    for failure in failures:
        print(f"FAIL     {failure}")
    print("Result: " + ("FAIL" if failures else "PASS"))
    return 1 if failures else 0


def _tasks_generate(args: argparse.Namespace) -> int:
    from boarding_pass.tasks.generate import generate

    written, removed = generate(args.split, args.root)
    for path in removed:
        print(f"removed  {path}")
    print(f"wrote {len(written)} task file(s) to {args.root / args.split}")
    return 0


def _tasks_show(args: argparse.Namespace) -> int:
    from boarding_pass.tasks.casefile import render_case_file
    from boarding_pass.tasks.store import dump_task, read_task, task_files

    paths = [p for p in task_files(args.root) if p.stem == args.id]
    if len(paths) != 1:
        print(f"{'no' if not paths else 'more than one'} task file named {args.id}.yaml under {args.root}",
              file=sys.stderr)
        return 1
    task = read_task(paths[0])
    print(f"# {paths[0]}")
    print(dump_task(task))
    print("# case file")
    print(render_case_file(task))
    return 0


def _grade(args: argparse.Namespace) -> int:
    from boarding_pass.grading.trials import TrialsError, grade_trials, report, write_grades

    try:
        grades = grade_trials(args.trials, args.split, args.root)
    except (TrialsError, OSError) as err:
        print(f"grade failed: {err}", file=sys.stderr)
        return 1
    for line in report(grades):
        print(line)
    if args.out:
        write_grades(grades, args.out)
        print(f"\nwrote {len(grades)} grade(s) to {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="boarding-pass")
    groups = parser.add_subparsers(dest="group", required=True)

    corpus = groups.add_parser("corpus", help="build the document corpus")
    corpus_cmds = corpus.add_subparsers(dest="command", required=True)

    freeze = corpus_cmds.add_parser(
        "freeze", help="record the SHA-256 of each downloaded file in the manifest (once)"
    )
    freeze.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    freeze.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    freeze.add_argument("--doc", action="append", help="freeze only this doc_id (repeatable)")
    freeze.set_defaults(func=_corpus_freeze)

    build = corpus_cmds.add_parser("build", help="parse the frozen documents into sections + report")
    build.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    build.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    build.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    build.add_argument("--doc", action="append", help="build only this doc_id (repeatable)")
    build.set_defaults(func=_corpus_build)

    env = groups.add_parser("env", help="the database the support agent acts on")
    env_cmds = env.add_subparsers(dest="command", required=True)
    seed = env_cmds.add_parser("seed", help="regenerate the seed CSVs of the base world")
    seed.add_argument("--out-dir", type=Path, default=DEFAULT_SEED_DIR)
    seed.set_defaults(func=_env_seed)
    check = env_cmds.add_parser("check", help="load the world, run the invariant checks, print coverage")
    check.add_argument("--seed-dir", type=Path, default=DEFAULT_SEED_DIR)
    check.set_defaults(func=_env_check)

    tasks = groups.add_parser("tasks", help="task files: check and show")
    tasks_cmds = tasks.add_subparsers(dest="command", required=True)
    tcheck = tasks_cmds.add_parser("check", help="validate every task file")
    tcheck.add_argument("--split", choices=["dev", "test", "train"])
    tcheck.add_argument("--root", type=Path, default=DEFAULT_TASKS_DIR)
    tcheck.set_defaults(func=_tasks_check)
    tgen = tasks_cmds.add_parser("generate", help="build a split's task files from data/tasks/plans/<split>.yaml")
    tgen.add_argument("--split", required=True, choices=["dev", "test", "train"])
    tgen.add_argument("--root", type=Path, default=DEFAULT_TASKS_DIR)
    tgen.set_defaults(func=_tasks_generate)
    tshow = tasks_cmds.add_parser("show", help="print a task and its case file")
    tshow.add_argument("id")
    tshow.add_argument("--root", type=Path, default=DEFAULT_TASKS_DIR)
    tshow.set_defaults(func=_tasks_show)

    grade = groups.add_parser("grade", help="grade rung 0-2 replies (JSONL trials) against the tasks' gold")
    grade.add_argument("--trials", type=Path, required=True,
                       help='JSONL, one {"task_id": ..., "trial": ..., "reply": ...} per line')
    grade.add_argument("--split", choices=["dev", "test", "train"], help="look task ids up in this split only")
    grade.add_argument("--out", type=Path, help="write one JSON line per trial with its Grade")
    grade.add_argument("--root", type=Path, default=DEFAULT_TASKS_DIR)
    grade.set_defaults(func=_grade)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
