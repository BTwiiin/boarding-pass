"""The sections table: one row per citable unit of a document, with a stable ID.

Parsers produce `SectionDraft`s in document order. `assemble` turns them into the document's
normalised text (sections joined by a blank line) and `Section` rows whose char_start/char_end
point into that text, so `doc_text[s.char_start:s.char_end] == s.text` always holds.
"""

from __future__ import annotations

import hashlib
from dataclasses import astuple, dataclass, field, fields
from pathlib import Path

import duckdb

SEPARATOR = "\n\n"


@dataclass
class SectionDraft:
    path: str  # e.g. "17.2.2", "annex.4", "front"
    parent_path: str | None
    level: int
    label: str  # the number as printed, e.g. "17.2.2" ("" if none)
    title: str
    text: str  # the section's own text (children excluded), verbatim apart from line joins
    pages: list[int]
    refs: list[str] = field(default_factory=list)  # paths of other sections it cites


@dataclass
class Section:
    section_id: str
    doc_id: str
    company: str
    doc_type: str
    path: str
    parent_id: str | None
    level: int
    label: str
    title: str
    text: str
    char_start: int
    char_end: int
    page_start: int | None
    page_end: int | None
    ord: int
    refs: list[str]
    text_sha256: str


def assemble(doc_id: str, company: str, doc_type: str, drafts: list[SectionDraft]) -> tuple[str, list[Section]]:
    sections: list[Section] = []
    pos = 0
    for ord_, draft in enumerate(drafts):
        if ord_:
            pos += len(SEPARATOR)
        start, end = pos, pos + len(draft.text)
        pos = end
        sections.append(
            Section(
                section_id=f"{doc_id}#{draft.path}",
                doc_id=doc_id,
                company=company,
                doc_type=doc_type,
                path=draft.path,
                parent_id=f"{doc_id}#{draft.parent_path}" if draft.parent_path else None,
                level=draft.level,
                label=draft.label,
                title=draft.title,
                text=draft.text,
                char_start=start,
                char_end=end,
                page_start=min(draft.pages) if draft.pages else None,
                page_end=max(draft.pages) if draft.pages else None,
                ord=ord_,
                refs=[f"{doc_id}#{ref}" for ref in draft.refs],
                text_sha256=hashlib.sha256(draft.text.encode("utf-8")).hexdigest(),
            )
        )
    doc_text = SEPARATOR.join(draft.text for draft in drafts)
    return doc_text, sections


_DDL = """
CREATE TABLE sections (
    section_id VARCHAR, doc_id VARCHAR, company VARCHAR, doc_type VARCHAR, path VARCHAR,
    parent_id VARCHAR, level INTEGER, label VARCHAR, title VARCHAR, text VARCHAR,
    char_start INTEGER, char_end INTEGER, page_start INTEGER, page_end INTEGER, ord INTEGER,
    refs VARCHAR[], text_sha256 VARCHAR
)
"""


def _sql_path(path: Path) -> str:
    return str(path).replace("'", "''")


def write_sections(sections: list[Section], path: Path) -> None:
    con = duckdb.connect()
    con.execute(_DDL)
    placeholders = ", ".join("?" for _ in fields(Section))
    con.executemany(f"INSERT INTO sections VALUES ({placeholders})", [astuple(s) for s in sections])
    con.execute(f"COPY (SELECT * FROM sections ORDER BY doc_id, ord) TO '{_sql_path(path)}' (FORMAT parquet)")


def read_sections(paths: list[Path]) -> list[Section]:
    if not paths:
        return []
    files = ", ".join(f"'{_sql_path(p)}'" for p in paths)
    rows = duckdb.connect().execute(f"SELECT * FROM read_parquet([{files}]) ORDER BY doc_id, ord").fetchall()
    return [Section(*row) for row in rows]


def combine(per_doc: list[Path], out: Path) -> None:
    """Union of the per-document files, in a fixed order, so the combined file is reproducible."""
    write_sections(read_sections(sorted(per_doc)), out)
