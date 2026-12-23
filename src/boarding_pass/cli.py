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
DEFAULT_IDENTITY = Path("data/private/identity.yaml")
DEFAULT_RUNS_DIR = Path("runs")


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


def _prompt_show(args: argparse.Namespace) -> int:
    from boarding_pass.config import ConfigError, load_experiment
    from boarding_pass.harness.prompt import PromptError, load_identity, show_messages
    from boarding_pass.harness.run import RunError, render_all
    from boarding_pass.tasks.store import read_task, task_files

    try:
        cfg = load_experiment(args.experiment, args.set or [])
        paths = [p for p in task_files(args.root, cfg.split) if p.stem == args.task_id]
        if len(paths) != 1:
            print(f"no task {args.task_id} in split '{cfg.split}' under {args.root}", file=sys.stderr)
            return 1
        messages = render_all(cfg, [read_task(paths[0])], load_identity(args.identity))[args.task_id]
    except (ConfigError, PromptError, RunError) as err:
        print(f"prompt show failed: {err}", file=sys.stderr)
        return 1
    print(show_messages(messages))
    return 0


def _run(args: argparse.Namespace) -> int:
    from boarding_pass.analysis.report import write_report
    from boarding_pass.config import ConfigError, load_experiment
    from boarding_pass.harness.prompt import PromptError
    from boarding_pass.harness.run import RunError, run_experiment

    overrides = list(args.set or []) + ([f"limit={args.limit}"] if args.limit else [])
    try:
        cfg = load_experiment(args.experiment, overrides)
        run_dir = run_experiment(cfg, overrides, runs_dir=args.runs_dir, resume=args.resume,
                                 identity_path=args.identity)
    except (ConfigError, PromptError, RunError, RuntimeError) as err:
        print(f"run failed: {err}", file=sys.stderr)
        return 1
    print()
    print(write_report(run_dir))
    print(f"run directory: {run_dir}")
    return 0


def _report(args: argparse.Namespace) -> int:
    from boarding_pass.analysis.report import build_report

    try:
        text = build_report(args.run_dir, args.compare)
    except FileNotFoundError as err:
        print(f"report failed: {err}", file=sys.stderr)
        return 1
    print(text)
    return 0


def _retrieval_build(args: argparse.Namespace) -> int:
    from statistics import median

    from boarding_pass.retrieval.chunks import CHUNKS_DIR, STRATEGIES, build_chunks, load_token_spans, write_chunks

    try:
        token_spans = load_token_spans()
    except FileNotFoundError as err:
        print(f"retrieval build failed: {err}", file=sys.stderr)
        return 1
    for name in STRATEGIES:
        chunks = build_chunks(name, token_spans)
        write_chunks(chunks, CHUNKS_DIR / f"{name}.jsonl")
        sizes = [c.n_tokens for c in chunks]
        print(f"{name}: {len(chunks)} chunks, tokens min {min(sizes)} / median {median(sizes):.0f} / max {max(sizes)}")
    print(f"wrote {CHUNKS_DIR}")
    return 0


def _retrieval_search(args: argparse.Namespace) -> int:
    from boarding_pass.retrieval.bm25 import BM25Index
    from boarding_pass.retrieval.chunks import read_chunks

    try:
        index = BM25Index(read_chunks(args.chunks))
    except FileNotFoundError as err:
        print(f"retrieval search failed: {err}", file=sys.stderr)
        return 1
    for rank, (chunk, score) in enumerate(index.search(args.query, args.k), 1):
        print(f"{rank}. {score:.2f}  {chunk.chunk_id}  {chunk.header}\n   {' '.join(chunk.body.split())[:200]}")
    return 0


def _retrieval_rewrite(args: argparse.Namespace) -> int:
    from boarding_pass.harness.prompt import PromptError
    from boarding_pass.llm.client import LLMClient
    from boarding_pass.retrieval.rewrite import RewriteError, generate, load_rewriter, queries_path
    from boarding_pass.tasks.store import load_tasks

    model = load_rewriter()
    path = queries_path(args.split, model)
    if path.exists():
        print(f"{path} exists: the queries for this prompt and model are already saved")
        return 0
    try:
        saved = generate(load_tasks(args.split), LLMClient(model).chat, path)
    except (PromptError, RewriteError, RuntimeError) as err:
        print(f"retrieval rewrite failed: {err}", file=sys.stderr)
        return 1
    for task_id, row in saved.items():
        print(f"{task_id}  {row['latency_s']:.1f}s  " + " | ".join(row["queries"]))
    print(f"wrote {path}")
    return 0


def _retrieval_fetch(args: argparse.Namespace) -> int:
    """The setup chosen on dev: structure chunks, company filter, embeddings, rewritten queries, terms."""
    from boarding_pass.retrieval.chunks import load_sections, read_chunks
    from boarding_pass.retrieval.context import K, fetch, save
    from boarding_pass.retrieval.embeddings import EMBEDDERS, EmbeddingIndex, load_model
    from boarding_pass.retrieval.rewrite import RewriteError, load_rewriter, queries_path, read_queries
    from boarding_pass.retrieval.terms import DefinedTerms
    from boarding_pass.tasks.store import load_tasks

    tasks, embedder = load_tasks(args.split), EMBEDDERS["qwen3-0.6b"]
    try:
        chunks, saved = read_chunks("structure"), queries_path(args.split, load_rewriter())
        queries = read_queries(saved, tasks)
        index = EmbeddingIndex(embedder, chunks, load_model(embedder))
    except (ImportError, OSError, RewriteError) as err:
        print(f"retrieval fetch failed: {err}", file=sys.stderr)
        return 1
    found = fetch(lambda q, k, keep: [c for c, _ in index.search(q, k, keep)], tasks, queries,
                  DefinedTerms(load_sections(), chunks).follow)
    setup = {"chunks": "structure", "embedder": f"{embedder.repo}@{embedder.revision}", "queries": saved.name,
             "merge": "turns", "company_filter": True, "terms": True, "k": K}
    path = save(found, tasks, setup, args.split)
    sizes = sorted(sum(c.n_tokens for c in chunks) for chunks in found.values())
    print(f"wrote {path}: {len(tasks)} tasks, {sizes[0]}-{sizes[-1]} tokens each")
    return 0


def _retrieval_eval(args: argparse.Namespace) -> int:
    import time
    from statistics import median

    from boarding_pass.retrieval.bm25 import BM25Index
    from boarding_pass.retrieval.chunks import STRATEGIES, load_sections, read_chunks
    from boarding_pass.retrieval.evaluate import evaluate, means
    from boarding_pass.retrieval.rewrite import RewriteError, load_rewriter, queries_path, read_queries
    from boarding_pass.retrieval.terms import DefinedTerms
    from boarding_pass.tasks.store import load_tasks

    tasks = load_tasks(args.split)
    try:
        chunks = {name: read_chunks(name) for name in STRATEGIES}
        rewritten = read_queries(queries_path(args.split, load_rewriter()), tasks) if args.rewritten else None
    except (FileNotFoundError, RewriteError) as err:
        print(f"retrieval eval failed: {err}", file=sys.stderr)
        return 1
    if args.search == "bm25":
        indexes = {name: BM25Index(c) for name, c in chunks.items()}
    else:
        from boarding_pass.retrieval.embeddings import EMBEDDERS, EmbeddingIndex, load_model

        embedder = EMBEDDERS[args.search.removeprefix("hybrid-")]
        try:
            model = load_model(embedder)
        except (ImportError, OSError) as err:
            print(f"retrieval eval failed: {err}\n(needs `uv run --group embeddings` and the downloaded model)",
                  file=sys.stderr)
            return 1
        indexes = {name: EmbeddingIndex(embedder, c, model) for name, c in chunks.items()}
        for name, index in indexes.items():
            if index.build_seconds is not None:
                print(f"embedded {len(index.chunks)} {name} chunks in {index.build_seconds:.1f} s")
        if args.search.startswith("hybrid-"):
            from boarding_pass.retrieval.hybrid import HybridIndex

            indexes = {name: HybridIndex([BM25Index(chunks[name]), index]) for name, index in indexes.items()}
    setup = args.search
    if args.rerank:
        from boarding_pass.retrieval.rerank import RERANKERS, RerankedIndex, load_reranker

        try:
            reranker = RERANKERS[args.rerank]
            indexes = {"structure": RerankedIndex(indexes["structure"], reranker, load_reranker(reranker))}
        except (ImportError, OSError) as err:
            print(f"retrieval eval failed: {err}\n(needs `uv run --group embeddings` and the downloaded model)",
                  file=sys.stderr)
            return 1
        setup += f" + {args.rerank}"
    results, times = {}, []

    def search(index):
        def run(query, k, keep):
            t0 = time.perf_counter()
            found = [c for c, _ in index.search(query, k, keep)]
            times.append(time.perf_counter() - t0)
            return found
        return run

    for name, index in indexes.items():
        if rewritten:  # with the company filter only: the message alone against message + queries
            for what, queries, merge in (("message", None, ""), ("+ queries, points", rewritten, "points"),
                                         ("+ queries, turns", rewritten, "turns")):
                results[f"{setup}, {name}, {what}"] = evaluate(search(index), tasks, by_company=True,
                                                                     queries=queries, merge=merge)
            if name == "structure":  # fixed windows cut definitions apart
                terms = DefinedTerms(load_sections(), chunks[name])
                results[f"{setup}, {name}, + queries, turns, terms"] = evaluate(
                    search(index), tasks, by_company=True, queries=rewritten, follow=terms.follow)
            continue
        for by_company in (False, True):
            label = f"{setup}, {name}, {'company filter' if by_company else 'no filter'}"
            results[label] = evaluate(search(index), tasks, by_company=by_company)
    first = next(iter(results.values()))
    print(f"{len(first)} of {len(tasks)} {args.split} tasks need a document, {sum(len(s.required) for s in first)} "
          f"requirements; means over tasks; median search time {1000 * median(times):.0f} ms\n")
    names = list(first[0].scores)
    print("| setup | " + " | ".join(names) + " |\n|---|" + "---|" * len(names))
    for label, scores in results.items():
        values = means(scores)
        print(f"| {label} | " + " | ".join(f"{values[n]:.0f}" if n.startswith("tokens") else f"{values[n]:.3f}" for n in names) + " |")
    if args.details:
        for label, scores in results.items():
            print(f"\n{label}: rank of the first hit per requirement (- = not in the first 100)")
            for s in scores:
                ranks = ", ".join(f"{'/'.join(r)}: {rank or '-'}" for r, rank in zip(s.required, s.ranks, strict=True))
                print(f"  {s.task_id}  {ranks}")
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

    prompt = groups.add_parser("prompt", help="prompt templates")
    prompt_cmds = prompt.add_subparsers(dest="command", required=True)
    pshow = prompt_cmds.add_parser("show", help="print the messages the model sees for one task")
    pshow.add_argument("experiment", help="experiment name (configs/experiments/<name>.yaml) or a .yaml path")
    pshow.add_argument("task_id")
    pshow.add_argument("--set", action="append", metavar="KEY=VALUE", help="config override (repeatable)")
    pshow.add_argument("--identity", type=Path, default=DEFAULT_IDENTITY, help=argparse.SUPPRESS)
    pshow.add_argument("--root", type=Path, default=DEFAULT_TASKS_DIR)
    pshow.set_defaults(func=_prompt_show)

    run = groups.add_parser("run", help="run an experiment (rungs 0-2) and print its report")
    run.add_argument("experiment", help="experiment name (configs/experiments/<name>.yaml) or a .yaml path")
    run.add_argument("--set", action="append", metavar="KEY=VALUE",
                     help="override a resolved config key, dotted (repeatable): --set model.sampling.temperature=0.7")
    run.add_argument("--resume", type=Path, metavar="RUN_DIR", help="continue a run: skip trials already graded")
    run.add_argument("--limit", type=int, metavar="N", help="only the first N tasks (= --set limit=N)")
    run.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR, help=argparse.SUPPRESS)
    run.add_argument("--identity", type=Path, default=DEFAULT_IDENTITY, help=argparse.SUPPRESS)
    run.set_defaults(func=_run)

    rep = groups.add_parser("report", help="print the report of a run")
    rep.add_argument("run_dir", type=Path)
    rep.add_argument("--compare", type=Path, metavar="OTHER_RUN_DIR",
                     help="add a paired bootstrap of the difference with another run")
    rep.set_defaults(func=_report)

    retrieval = groups.add_parser("retrieval", help="chunks and search over the corpus")
    retrieval_cmds = retrieval.add_subparsers(dest="command", required=True)
    rbuild = retrieval_cmds.add_parser("build", help="cut the corpus into chunks (both strategies)")
    rbuild.set_defaults(func=_retrieval_build)
    rsearch = retrieval_cmds.add_parser("search", help="search the chunks with BM25")
    rsearch.add_argument("query")
    rsearch.add_argument("--chunks", choices=["fixed", "structure"], default="structure")
    rsearch.add_argument("-k", type=int, default=5)
    rsearch.set_defaults(func=_retrieval_search)

    rrewrite = retrieval_cmds.add_parser("rewrite", help="write the search queries of a split with the local model")
    rrewrite.add_argument("--split", choices=["dev", "test", "train"], default="dev")
    rrewrite.set_defaults(func=_retrieval_rewrite)
    rfetch = retrieval_cmds.add_parser("fetch", help="save the sections a RAG run puts into the prompt")
    rfetch.add_argument("--split", choices=["dev", "test", "train"], default="dev")
    rfetch.set_defaults(func=_retrieval_fetch)
    reval = retrieval_cmds.add_parser("eval", help="score a search on the tasks that need a document")
    reval.add_argument("--search", default="bm25",
                       choices=["bm25", "qwen3-0.6b", "gemma-300m", "hybrid-qwen3-0.6b", "hybrid-gemma-300m"])
    reval.add_argument("--rerank", choices=["bge-v2-m3", "qwen3-reranker-0.6b"],
                       help="sort each query's best 50 again with this model (structure chunks only)")
    reval.add_argument("--split", choices=["dev", "test", "train"], default="dev")
    reval.add_argument("--rewritten", action="store_true",
                       help="compare the message alone with message + the saved rewritten queries")
    reval.add_argument("--details", action="store_true", help="also print the rank of every requirement")
    reval.set_defaults(func=_retrieval_eval)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
