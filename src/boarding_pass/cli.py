"""Command-line entry point: `boarding-pass <group> <command>`. Run it from the repo root."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from boarding_pass.corpus import manifest

DEFAULT_MANIFEST = Path("data/corpus_manifest.csv")
DEFAULT_RAW_DIR = Path("data/private/raw")
DEFAULT_OUT_DIR = Path("data/private")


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

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
