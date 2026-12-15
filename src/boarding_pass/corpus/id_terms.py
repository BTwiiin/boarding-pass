"""Keep the airline's name (and other listed names) out of section IDs.

Section IDs and citations are used in committed task files and the rule table, so they must never
contain the airline's name or its product names. The terms live in the git-ignored data/private/id_terms.csv
(columns: term, slug), because the code is public:
- a definition whose term matches a listed term gets the listed neutral slug (def/<slug>) and
  citation ("Definition: <slug words>");
- a term with an empty slug is only denied;
- the build fails if any section ID or citation contains a listed term (compared without spaces
  or punctuation).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from boarding_pass.corpus.sections import SectionDraft


@dataclass
class IdTerm:
    term: str
    slug: str  # "" = deny only


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def load(path: Path) -> list[IdTerm]:
    if not path.exists():
        raise FileNotFoundError(
            f"{path} is missing: list the names that must never appear in section IDs (columns term,slug)"
        )
    with path.open(newline="", encoding="utf-8") as f:
        return [IdTerm(r["term"].strip(), r["slug"].strip()) for r in csv.DictReader(f) if r["term"].strip()]


def rename_definitions(drafts: list[SectionDraft], terms: list[IdTerm]) -> list[str]:
    """Give definitions of listed terms their neutral slug. Returns notes for the report."""
    renames: dict[str, str] = {}
    for d in drafts:
        if not d.path.startswith("def/"):
            continue
        for t in terms:
            if t.slug and _key(d.title) == _key(t.term):
                renames[d.path] = f"def/{t.slug}"
                d.citation = f"Definition: {t.slug.replace('-', ' ')}"
    for d in drafts:
        d.path = renames.get(d.path, d.path)
        d.parent_path = renames.get(d.parent_path, d.parent_path) if d.parent_path else d.parent_path
        d.refs = [renames.get(r, r) for r in d.refs]
    return [f"a listed definition term -> {new}" for new in renames.values()]


def denied(values: list[str], terms: list[IdTerm]) -> list[str]:
    """The values (section IDs or citations) that contain a listed term."""
    keys = [_key(t.term) for t in terms if _key(t.term)]
    return [v for v in values if any(k in _key(v) for k in keys)]
