"""The build report: per-document checks plus cross-document checks, as Markdown.

The report lives in the git-ignored data/private/ folder because it quotes section titles and
short excerpts. Checks marked FAIL make the build exit non-zero.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from boarding_pass.corpus.pdf_lines import Extraction
from boarding_pass.corpus.sections import Section

SHORT_CHARS, LONG_CHARS = 40, 4000
MIN_COVERAGE = 0.98
SAMPLE_SIZE, SAMPLE_SEED = 10, 0

# The gcc-page notice says these Hungary clauses are not enforced against consumers.
# Until the HTML parser reads them from gcc-page itself, they are listed here.
NOTICE_DOC, NOTICE_CLAUSES = "gcc-hu", ("17.2.2", "17.2.5", "18.2.9")

# Operating-company names ("<Name> Hungary Ltd.", "<Name> UK Limited", ...) differ between otherwise
# identical clauses; mask them so only real wording differences count.
_COMPANY_NAMES = re.compile(r"(?:[A-Z][\w.&'’-]* ){1,3}(?:Hungary|UK|Malta)(?: Limited| Ltd\.?| Zrt\.?)?")


@dataclass
class DocResult:
    doc_id: str
    effective_date: str
    extraction: Extraction
    sections: list[Section]
    warnings: list[str]
    shape_titles: list[str] = field(default_factory=list)  # titles inferred from a short line


@dataclass
class Report:
    markdown: str
    failures: list[str] = field(default_factory=list)


def _nonspace(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


def _excerpt(text: str, n: int = 90) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= n else flat[: n - 1] + "…"


def _doc_section(doc: DocResult, failures: list[str]) -> list[str]:
    ex, secs = doc.extraction, doc.sections
    kept_chars = sum(_nonspace(line.text) for line in ex.lines)
    section_chars = sum(_nonspace(s.text) for s in secs)
    coverage = section_chars / kept_chars if kept_chars else 0.0
    removed_share = ex.chars_removed / ex.chars_total if ex.chars_total else 0.0
    levels = Counter(s.level for s in secs)
    ids = Counter(s.section_id for s in secs)
    duplicates = [sid for sid, n in ids.items() if n > 1]
    numbered = [s for s in secs if s.path not in ("front", "annex")]
    definitions = [s for s in secs if s.path.startswith("def/")]
    empty = [s.path for s in numbered if not s.title and s.text.strip() == f"{s.label}."]
    short = [s.path for s in numbered if s.path not in empty and _nonspace(s.text) < SHORT_CHARS and not s.title]
    long_ = [(s.path, len(s.text)) for s in secs if len(s.text) > LONG_CHARS]

    if duplicates:
        failures.append(f"{doc.doc_id}: duplicate section IDs {duplicates}")
    if coverage < MIN_COVERAGE:
        failures.append(f"{doc.doc_id}: coverage {coverage:.1%} below {MIN_COVERAGE:.0%}")

    out = [
        f"## {doc.doc_id} (effective {doc.effective_date or '?'})",
        "",
        "| Check | Result |",
        "|---|---|",
        f"| Pages / kept lines | {ex.n_pages} / {len(ex.lines)} |",
        f"| Body font size | {ex.body_size} pt |",
        f"| Tables detected by pdfplumber | {ex.n_tables} (read as text lines) |",
        f"| Sections | {len(secs)} (by level: {dict(sorted(levels.items()))}) |",
        f"| Coverage (kept text that ended up in a section) | {coverage:.1%} |",
        f"| Removed as page furniture | {removed_share:.1%} of characters |",
        f"| Duplicate IDs | {duplicates or 'none'} |",
        f"| Defined terms (own sections) | {len(definitions)} |",
        f"| Titles inferred from a short body-size line | {len(doc.shape_titles)} |",
        f"| Numbering notes | {len(doc.warnings)} |",
        f"| Empty sections | {empty or 'none'} |",
        f"| Very short sections (< {SHORT_CHARS} chars, no title) | {short or 'none'} |",
        f"| Very long sections (> {LONG_CHARS} chars) | {long_ or 'none'} |",
        "",
        "**Removed page furniture** (digits shown as #): "
        + (", ".join(f"`{k}` ×{n}" for k, n in ex.removed.most_common()) or "none"),
        "",
    ]
    if doc.warnings:
        out += ["**Numbering notes** (check each against the PDF):", ""]
        out += [f"- {w}" for w in doc.warnings] + [""]
    if doc.shape_titles:
        by_path = {s.path: s for s in secs}
        out += ["**Titles inferred from line shape** (body-size line, short, title-like): "
                + "; ".join(f"{p} {by_path[p].title}" for p in doc.shape_titles), ""]
    top = [s for s in secs if s.level == 1 or s.path == "annex"]
    out += ["**Top-level structure:** " + "; ".join(f"{s.path} {s.title}".strip() for s in top), ""]
    rng = random.Random(SAMPLE_SEED)
    sample = sorted(rng.sample(numbered, min(SAMPLE_SIZE, len(numbered))), key=lambda s: s.ord)
    out += [f"**{len(sample)} random sections to compare with the PDF** (seed {SAMPLE_SEED}):", ""]
    out += [f"- [ ] `{s.section_id}` p{s.page_start}: {_excerpt(s.text)}" for s in sample]
    return out + [""]


def _normalise_for_compare(text: str) -> list[str]:
    return _COMPANY_NAMES.sub("<COMPANY>", text).split()


def _cross_gcc(by_doc: dict[str, list[Section]]) -> list[str]:
    gccs = sorted(d for d, secs in by_doc.items() if secs and secs[0].doc_type == "gcc")
    if len(gccs) < 2:
        return []
    paths = {d: {s.path: s for s in by_doc[d]} for d in gccs}
    all_paths = sorted(set().union(*paths.values()), key=lambda p: min(paths[d][p].ord for d in gccs if p in paths[d]))
    common = [p for p in all_paths if all(p in paths[d] for d in gccs)]
    partial = [p for p in all_paths if p not in common]
    buckets: Counter = Counter()
    differing: list[str] = []
    for p in common:
        base = _normalise_for_compare(paths[gccs[0]][p].text)
        ratio = min(
            SequenceMatcher(None, base, _normalise_for_compare(paths[d][p].text), autojunk=False).ratio()
            for d in gccs[1:]
        )
        if ratio == 1.0:
            buckets["identical"] += 1
        elif ratio >= 0.9:
            buckets["near-duplicate (≥ 0.9)"] += 1
        else:
            buckets["different (< 0.9)"] += 1
            differing.append(f"{p} ({ratio:.2f})")
    out = [
        f"## Cross-document: near-duplicate sections across {', '.join(gccs)}",
        "",
        "Same section path in every GCC, own text compared word by word, company names masked. "
        "The lowest similarity against the first document is used.",
        "",
        f"- Paths in all {len(gccs)} documents: {len(common)} → {dict(buckets)}",
        f"- Paths missing from at least one document: {len(partial)}",
    ]
    for p in partial:
        have = [d for d in gccs if p in paths[d]]
        out.append(f"  - `{p}` only in {have}")
    out += ["", "**Sections that differ (< 0.9)** — candidates for the near-duplicate hard case:", ""]
    out += [", ".join(differing) or "none", ""]
    return out


def _notice_check(by_doc: dict[str, list[Section]], failures: list[str]) -> list[str]:
    if NOTICE_DOC not in by_doc:
        return []
    paths = {s.path: s for s in by_doc[NOTICE_DOC]}
    out = ["## Cross-document: gcc-page notice vs gcc-hu", ""]
    for clause in NOTICE_CLAUSES:
        section = paths.get(clause)
        if section is None:
            msg = (
                f"VERSION MISMATCH: the gcc-page notice cites clause {clause} of the Hungary conditions, "
                f"but {NOTICE_DOC}#{clause} does not exist in the downloaded {NOTICE_DOC}"
            )
            failures.append(msg)
            out.append(f"- **{msg}**")
        else:
            parent = paths.get(section.parent_id.split("#", 1)[1]) if section.parent_id else None
            parent_title = f" (under {parent.path} {parent.title})" if parent else ""
            out.append(f"- `{section.section_id}` present{parent_title}: {_excerpt(section.text, 120)}")
    return out + [""]


def render(built: list[DocResult], all_sections: dict[str, list[Section]], skipped: list[str]) -> Report:
    failures: list[str] = []
    body: list[str] = []
    for doc in built:
        body += _doc_section(doc, failures)
    body += _notice_check(all_sections, failures)
    body += _cross_gcc(all_sections)
    head = [
        "# Corpus build report",
        "",
        f"Built in this run: {', '.join(d.doc_id for d in built) or 'none'}. "
        f"Skipped (no parser yet): {', '.join(skipped) or 'none'}.",
        "",
        "**Result: " + ("FAIL**" if failures else "PASS**"),
        "",
    ]
    head += [f"- FAIL: {f}" for f in failures] + ([""] if failures else [])
    return Report(markdown="\n".join(head + body) + "\n", failures=failures)
