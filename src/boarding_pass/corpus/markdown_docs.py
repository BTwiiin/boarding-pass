"""Synthetic documents written in Markdown (data/public/synthetic/*.md) -> sections.

File layout:
  ---                      front matter: doc_id, company, doc_type, effective_date, status
  # Title
  > **INVENTED FOR THIS PROJECT ...**   the notice: visible in the repo, never in a section
  ## Heading               a section (path = slug of the heading) with its paragraphs and bullets
  | id | ... |             table rows: one child section each, path = the row's id

Inside the project these documents are the airline's own fee sheet and support policy, so the
notice is required (a file without one is refused) but excluded from section text. The build
fails if any notice sentence shows up in any section of any document, or a word in FICTION_TERMS
in a section of a synthetic document (`forbidden_phrases` gives the report what to look for).

Rendering: Markdown emphasis (`**`) is dropped, `code` spans are kept. A row renders as
"<id>: <first cell>" followed by "<column>: <cell>" for each other non-empty cell.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from boarding_pass.corpus.gcc import slugify
from boarding_pass.corpus.sections import SectionDraft

NOTICE_MARKER = "INVENTED FOR THIS PROJECT"
# Words that would tell the agent a document is invented; checked in the synthetic documents.
FICTION_TERMS = ("synthetic", "invented", "made up", "fictional", "this corpus", "this project", "stands in")
FRONT_MATTER_KEYS = ("doc_id", "company", "doc_type", "effective_date", "status")
_EMPHASIS = re.compile(r"\*\*(.+?)\*\*")
_ROW = re.compile(r"^\|(.*)\|\s*$")
_SEPARATOR = re.compile(r"^\|(\s*:?-+:?\s*\|)+\s*$")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


@dataclass
class MarkdownDoc:
    meta: dict[str, str]
    drafts: list[SectionDraft]
    lines: list[str]  # rendered section lines, in order (the report's extraction lines)
    notice: str  # the excluded notice, as plain text
    warnings: list[str] = field(default_factory=list)


def plain(text: str) -> str:
    return " ".join(_EMPHASIS.sub(r"\1", text).split())


def notice_sentences(notice: str) -> list[str]:
    """The notice's sentences (each must never appear in a section), plus the fixed marker."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", notice) if len(s.strip()) >= 20]
    return [NOTICE_MARKER] + sentences


def forbidden_phrases(synthetic_dir: Path) -> list[str | tuple[str, frozenset[str]]]:
    """What no section may contain: every sentence of every synthetic file's notice (in any
    document), and the FICTION_TERMS (in the synthetic documents only: real documents are verbatim
    and may use those words). Read from all files on every build, so a partial build checks them too."""
    paths = sorted(synthetic_dir.glob("*.md"))
    phrases: list[str | tuple[str, frozenset[str]]] = []
    for path in paths:
        phrases += [s for s in notice_sentences(parse_markdown(path).notice) if s not in phrases]
    synthetic_ids = frozenset(p.stem for p in paths)
    return phrases + [(t, synthetic_ids) for t in FICTION_TERMS]


def read_front_matter(path: Path) -> tuple[dict[str, str], list[str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{path.name}: no front matter (first line must be ---)")
    end = lines.index("---", 1)
    meta = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    missing = [k for k in FRONT_MATTER_KEYS if k not in meta]
    if missing:
        raise ValueError(f"{path.name}: front matter misses {missing}")
    if meta["doc_id"] != path.stem:
        raise ValueError(f"{path.name}: doc_id {meta['doc_id']!r} must equal the file name")
    return meta, lines[end + 1 :]


def _cells(line: str) -> list[str]:
    return [plain(c) for c in _ROW.match(line).group(1).split("|")]


def parse_markdown(path: Path) -> MarkdownDoc:
    meta, body = read_front_matter(path)
    drafts: list[SectionDraft] = []
    notice_parts: list[str] = []
    heading: SectionDraft | None = None
    header: list[str] | None = None
    seen_title = False
    in_paragraph = False  # the previous line was paragraph or list text (Markdown soft wrap)

    for raw in body:
        line = raw.rstrip()
        if not line.strip():
            header, in_paragraph = None, False  # a blank line ends a table or a paragraph
            continue
        if line.startswith("# "):
            if seen_title:
                raise ValueError(f"{path.name}: more than one '# ' title")
            seen_title = True
            title = plain(line[2:])
            drafts.append(SectionDraft(path="front", parent_path=None, level=0, label="", title=title,
                                       text=title, pages=[1], citation="Title"))
            continue
        if line.startswith(">") and (notice_parts or NOTICE_MARKER in line) and heading is None:
            notice_parts.append(line.lstrip("> ").strip())  # the notice: kept out of every section
            continue
        if line.startswith("## "):
            name = plain(line[3:])
            heading = SectionDraft(path=slugify(name), parent_path=None, level=1, label=name, title=name,
                                   text=name, pages=[1], citation=name)
            drafts.append(heading)
            header = None
            continue
        if heading is None:
            raise ValueError(f"{path.name}: text before the first '## ' heading: {line[:40]!r}")
        if _SEPARATOR.match(line):
            continue
        if _ROW.match(line):
            cells = _cells(line)
            if header is None:
                header = cells
                if header[0] != "id":
                    raise ValueError(f"{path.name}: table under '{heading.title}' has no leading id column")
                continue
            if len(cells) != len(header):
                raise ValueError(f"{path.name}: row {cells[0]!r} has {len(cells)} cells, header {len(header)}")
            row_id, first, rest = cells[0], cells[1], list(zip(header[2:], cells[2:]))
            text = "\n".join([f"{row_id}: {first}"] + [f"{h}: {c}" for h, c in rest if c])
            drafts.append(SectionDraft(path=row_id, parent_path=heading.path, level=2, label=row_id,
                                       title=first if len(header) > 2 else "", text=text, pages=[1],
                                       citation=row_id))
            continue
        # A line that starts no new list item continues the paragraph or item above it.
        new_block = not in_paragraph or LIST_ITEM.match(line)
        heading.text += ("\n" if new_block else " ") + plain(line)
        in_paragraph = True

    if not notice_parts:
        raise ValueError(f"{path.name}: no '> **{NOTICE_MARKER} ...**' notice under the title")
    row_ids = {d.path for d in drafts if d.level == 2}
    for d in drafts:  # references to table rows, e.g. "(idv-5)" or `call-centre-service`
        if d.level == 0:
            continue
        own = d.text.split(":", 1)[1] if d.level == 2 else d.text  # not the row's own id
        d.refs = [i for i in sorted(row_ids) if i != d.path and re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", own)]
    warnings = [f"status is '{meta['status']}'"] if meta["status"] != "final" else []
    lines = [l for d in drafts for l in d.text.split("\n")]
    return MarkdownDoc(meta, drafts, lines, plain(" ".join(notice_parts)), warnings)
