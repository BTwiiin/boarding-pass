"""Corpus manifest: the list of hand-downloaded source files and their frozen hashes.

The manifest (data/corpus_manifest.csv) is committed. The files it describes live in the
git-ignored data/private/raw/. `freeze` records each file's SHA-256 once; after that,
`verify` refuses to continue if any file differs, so every build uses exactly the same corpus.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
from dataclasses import astuple, dataclass, field
from datetime import date
from pathlib import Path

COLUMNS = (
    "doc_id",
    "filename",
    "company",
    "doc_type",
    "download_date",
    "effective_date",
    "sha256",
    "notes",
)
COMPANIES = frozenset({"hu", "uk", "mt", "all", "eu"})
DOC_TYPES = frozenset({"gcc", "web_page", "fees", "product_terms", "law", "guidance"})
EXTENSIONS = frozenset({"pdf", "html"})  # every raw file is named {doc_id}.{ext}

DOC_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")  # becomes the prefix of every section ID
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
IGNORED_RAW_FILES = frozenset({".DS_Store"})


@dataclass
class ManifestRow:
    doc_id: str
    filename: str
    company: str
    doc_type: str
    download_date: str
    effective_date: str
    sha256: str
    notes: str


class ManifestError(Exception):
    """Raised with every problem found, not just the first, so one run shows all fixes needed."""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass
class FreezeResult:
    newly_frozen: list[str] = field(default_factory=list)
    already_frozen: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --- reading and writing -------------------------------------------------------------------


def read_manifest(path: Path) -> list[ManifestRow]:
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = tuple(reader.fieldnames or ())
        if header != COLUMNS:
            raise ManifestError(
                [f"{path}: header must be exactly {','.join(COLUMNS)} (found {','.join(header)})"]
            )
        rows = []
        for line_no, record in enumerate(reader, start=2):
            if None in record:  # more cells than columns, e.g. an unquoted comma in notes
                raise ManifestError([f"{path}:{line_no}: too many cells; quote the notes field"])
            rows.append(ManifestRow(**{c: (record[c] or "").strip() for c in COLUMNS}))
        return rows


def write_manifest(path: Path, rows: list[ManifestRow]) -> None:
    """Write atomically (temp file, then rename) so a crash never leaves a half-written manifest."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(astuple(row) for row in rows)
    os.replace(tmp, path)


# --- checks --------------------------------------------------------------------------------


def _is_iso_date(value: str) -> bool:
    try:
        return len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def validate_rows(rows: list[ManifestRow]) -> list[str]:
    """Check the manifest's own content (no file access). Returns a list of problems."""
    problems: list[str] = []
    seen_ids: set[str] = set()
    seen_files: set[str] = set()
    for i, row in enumerate(rows, start=1):
        where = f"row {i} ({row.doc_id or '<no doc_id>'})"
        if not DOC_ID_RE.match(row.doc_id):
            problems.append(f"{where}: doc_id must be lowercase letters/digits joined by '-'")
        if row.doc_id in seen_ids:
            problems.append(f"{where}: duplicate doc_id")
        seen_ids.add(row.doc_id)

        allowed = sorted(f"{row.doc_id}.{ext}" for ext in EXTENSIONS)
        if row.filename not in allowed:
            problems.append(f"{where}: filename must be one of {allowed}")
        elif row.filename in seen_files:
            problems.append(f"{where}: filename used by another row")
        seen_files.add(row.filename)

        if row.company not in COMPANIES:
            problems.append(f"{where}: company must be one of {sorted(COMPANIES)}")
        if row.doc_type not in DOC_TYPES:
            problems.append(f"{where}: doc_type must be one of {sorted(DOC_TYPES)}")
        if not _is_iso_date(row.download_date):
            problems.append(f"{where}: download_date must be YYYY-MM-DD")
        if row.effective_date and not _is_iso_date(row.effective_date):
            problems.append(f"{where}: effective_date must be YYYY-MM-DD or empty")
        if row.sha256 and not SHA256_RE.match(row.sha256):
            problems.append(f"{where}: sha256 must be 64 lowercase hex characters or empty")
    return problems


def check_files(rows: list[ManifestRow], raw_dir: Path, only: set[str] | None = None) -> list[str]:
    """Every row has its file, and every file in raw_dir has a row (nothing silently left out).

    With `only`, missing files are reported just for those doc_ids (the rest may still be pending).
    Folders (e.g. a browser's "_files/" folder next to a saved page) are ignored.
    """
    if not raw_dir.is_dir():
        return [f"raw folder not found: {raw_dir}"]
    problems = [
        f"{row.doc_id}: file not found: {raw_dir / row.filename}"
        for row in rows
        if (only is None or row.doc_id in only) and not (raw_dir / row.filename).is_file()
    ]
    listed = {row.filename for row in rows}
    for path in sorted(raw_dir.iterdir()):
        if path.is_file() and path.name not in listed and path.name not in IGNORED_RAW_FILES:
            problems.append(f"{path.name}: in the raw folder but not in the manifest (add a row or move it out)")
    return problems


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _changed_message(row: ManifestRow, actual: str) -> str:
    return (
        f"{row.doc_id}: file differs from its frozen hash "
        f"(frozen {row.sha256[:12]}…, now {actual[:12]}…). If you re-downloaded it on purpose: "
        "clear its sha256 cell, update download_date, freeze again, and log it in "
        "docs/corpus_build_log.md."
    )


# --- the two operations --------------------------------------------------------------------


def _check_only(rows: list[ManifestRow], only: set[str] | None) -> list[str]:
    known = {row.doc_id for row in rows}
    return [f"--doc {d}: no such doc_id in the manifest" for d in sorted((only or set()) - known)]


def freeze(manifest_path: Path, raw_dir: Path, only: set[str] | None = None) -> FreezeResult:
    """Fill in sha256 for rows that don't have one yet. Never overwrites an existing hash.

    With `only`, just those doc_ids are hashed. All checks run before anything is written:
    on any problem the manifest stays untouched.
    """
    rows = read_manifest(manifest_path)
    problems = validate_rows(rows) + _check_only(rows, only) + check_files(rows, raw_dir, only)
    if problems:
        raise ManifestError(problems)

    result = FreezeResult()
    for row in rows:
        if only is not None and row.doc_id not in only:
            continue
        actual = sha256_file(raw_dir / row.filename)
        if not row.sha256:
            row.sha256 = actual
            result.newly_frozen.append(row.doc_id)
        elif row.sha256 == actual:
            result.already_frozen.append(row.doc_id)
        else:
            problems.append(_changed_message(row, actual))
        if not row.effective_date and row.doc_type != "web_page":  # a web page's version is its download date
            result.warnings.append(f"{row.doc_id}: effective_date is empty")
    if problems:
        raise ManifestError(problems)

    if result.newly_frozen:
        write_manifest(manifest_path, rows)
    return result


def verify(manifest_path: Path, raw_dir: Path, only: set[str] | None = None) -> list[ManifestRow]:
    """Gate for the corpus build: the manifest is valid and the selected rows are frozen and unchanged.

    Returns the selected rows (all rows if `only` is None).
    """
    rows = read_manifest(manifest_path)
    problems = validate_rows(rows) + _check_only(rows, only) + check_files(rows, raw_dir, only)
    if problems:
        raise ManifestError(problems)
    rows = [row for row in rows if only is None or row.doc_id in only]
    for row in rows:
        if not row.sha256:
            problems.append(f"{row.doc_id}: not frozen yet (run: boarding-pass corpus freeze)")
            continue
        actual = sha256_file(raw_dir / row.filename)
        if actual != row.sha256:
            problems.append(_changed_message(row, actual))
    if problems:
        raise ManifestError(problems)
    return rows
