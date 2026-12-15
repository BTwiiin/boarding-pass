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

# Sections that must exist; a missing one fails the build (it would mean a parser or version problem).
REQUIRED = {
    "eu261": ["art5.1.c", "art7.1.a", "art7.1.c", "art8.1.a", "art9", "art13"],
    "uk261": ["art5.1.c", "art7.1.a", "art7.1.c", "art8.1.a", "art9"],
    "reg2027": ["art3a", "art6", "annex"],
    "montreal": ["art17", "art19", "art21", "art22", "art29", "art57"],
}
# Article numbers 1..N must all be present (letters such as 3a are extra), except those known
# to be absent from the text (Article 4 of 2027/97 was deleted by Regulation 889/2002).
EXPECTED_ARTICLES = {"eu261": 19, "uk261": 19, "reg2027": 8, "montreal": 57}
ABSENT_ARTICLES = {"reg2027": {4}}
# Documents compared section by section (same path), with company names masked.
COMPARE_GROUPS = [("gcc-hu", "gcc-mt", "gcc-uk"), ("eu261", "uk261")]

# The gcc-page notice says these Hungary clauses are not enforced against consumers.
# Until the HTML parser reads them from gcc-page itself, they are listed here.
NOTICE_ID = "gcc-page#notice-unenforced-clauses"  # cites clauses of the Hungary conditions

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
    source_chars: int | None = None  # non-space chars the parser read; None = the extraction's lines
    extra_rows: list[tuple[str, str]] = field(default_factory=list)  # doc-type specific checks
    extra_blocks: list[str] = field(default_factory=list)  # doc-type specific Markdown
    failures: list[str] = field(default_factory=list)  # found by the build itself (e.g. denied IDs)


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
    kept_chars = doc.source_chars if doc.source_chars is not None else sum(_nonspace(l.text) for l in ex.lines)
    section_chars = sum(_nonspace(s.text) for s in secs)
    coverage = section_chars / kept_chars if kept_chars else 0.0
    removed_share = ex.chars_removed / ex.chars_total if ex.chars_total else 0.0
    levels = Counter(s.level for s in secs)
    ids = Counter(s.section_id for s in secs)
    duplicates = [sid for sid, n in ids.items() if n > 1]
    numbered = [s for s in secs if s.path not in ("front", "annex")]
    has_children = {s.parent_id for s in secs if s.parent_id}
    empty = [
        s.path for s in numbered
        if s.section_id not in has_children
        and not _nonspace(s.text.replace(s.title, "").replace(s.label, "", 1).strip(" .\n"))
    ]
    short = [s.path for s in numbered if s.path not in empty and _nonspace(s.text) < SHORT_CHARS and not s.title]
    long_ = [(s.path, len(s.text)) for s in secs if len(s.text) > LONG_CHARS]

    citations = Counter(s.citation for s in secs)
    duplicate_citations = [c for c, n in citations.items() if n > 1 or not c]
    if duplicates:
        failures.append(f"{doc.doc_id}: duplicate section IDs {duplicates}")
    if duplicate_citations:
        failures.append(f"{doc.doc_id}: citations empty or not unique {duplicate_citations}")
    if coverage < MIN_COVERAGE:
        failures.append(f"{doc.doc_id}: coverage {coverage:.1%} below {MIN_COVERAGE:.0%}")
    failures.extend(f"{doc.doc_id}: {f}" for f in doc.failures)

    out = [
        f"## {doc.doc_id} (effective {doc.effective_date or '?'})",
        "",
        "| Check | Result |",
        "|---|---|",
        f"| Pages / kept lines | {ex.n_pages} / {len(ex.lines)} |",
        f"| Body font size | {ex.body_size} pt |",
        f"| Tables detected by pdfplumber | {ex.n_tables} |",
        f"| Sections | {len(secs)} (by level: {dict(sorted(levels.items()))}) |",
        f"| Coverage (kept text that ended up in a section) | {coverage:.1%} |",
        f"| Removed as page furniture | {removed_share:.1%} of characters |",
        f"| Duplicate IDs | {duplicates or 'none'} |",
        f"| Duplicate or empty citations | {duplicate_citations or 'none'} |",
        *[f"| {label} | {value} |" for label, value in doc.extra_rows],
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
    out += doc.extra_blocks
    paths = {s.path for s in secs}
    missing = [p for p in REQUIRED.get(doc.doc_id, []) if p not in paths]
    if missing:
        failures.append(f"{doc.doc_id}: required sections missing: {missing}")
    if doc.doc_id in EXPECTED_ARTICLES:
        found = {int(m.group(1)) for p in paths if (m := re.fullmatch(r"art(\d+)[a-z]?", p))}
        expected = set(range(1, EXPECTED_ARTICLES[doc.doc_id] + 1)) - ABSENT_ARTICLES.get(doc.doc_id, set())
        gaps = sorted(expected - found)
        extra = sorted(n for n in found if n > EXPECTED_ARTICLES[doc.doc_id])
        if gaps or extra:
            failures.append(f"{doc.doc_id}: articles missing {gaps}, unexpected {extra}")
    top = [s for s in secs if s.level == 1 and not s.path.startswith(("rec", "fn"))]
    out += ["**Top-level structure:** " + "; ".join(f"{s.path} {s.title}".strip() for s in top), ""]
    rng = random.Random(SAMPLE_SEED)
    sample = sorted(rng.sample(numbered, min(SAMPLE_SIZE, len(numbered))), key=lambda s: s.ord)
    out += [f"**{len(sample)} random sections to compare with the PDF** (seed {SAMPLE_SEED}):", ""]
    out += [f"- [ ] `{s.section_id}` p{s.page_start}: {_excerpt(s.text)}" for s in sample]
    return out + [""]


def _normalise_for_compare(text: str) -> list[str]:
    return _COMPANY_NAMES.sub("<COMPANY>", text).split()


def _cross_group(by_doc: dict[str, list[Section]], group: tuple[str, ...]) -> list[str]:
    gccs = [d for d in group if d in by_doc]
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
        f"## Cross-document: same-path sections across {', '.join(gccs)}",
        "",
        "Same section path in every document of the group, own text compared word by word, "
        "operating-company names masked. The lowest similarity against the first document is used.",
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
    """The conditions page's notice names clauses of the Hungary conditions without naming a
    version: each cited clause must exist in the downloaded gcc-hu, or the versions differ."""
    notice_doc = NOTICE_ID.split("#", 1)[0]
    if notice_doc not in by_doc:
        return []
    notice = next((s for s in by_doc[notice_doc] if s.section_id == NOTICE_ID), None)
    out = [f"## Cross-document: {NOTICE_ID} vs the conditions it cites", ""]
    if notice is None or not notice.refs:
        msg = f"{NOTICE_ID} missing or cites no clauses"
        failures.append(msg)
        return out + [f"- **{msg}**", ""]
    by_id = {s.section_id: s for secs in by_doc.values() for s in secs}
    for ref in notice.refs:
        section = by_id.get(ref)
        target_doc = ref.split("#", 1)[0]
        if section is None:
            msg = (
                f"VERSION MISMATCH: the notice cites clause {ref.split('#', 1)[1]}, but {ref} does not "
                f"exist in the downloaded {target_doc}"
                if target_doc in by_doc else f"{ref}: {target_doc} not built in this run"
            )
            failures.append(msg)
            out.append(f"- **{msg}**")
        else:
            parent = by_id.get(section.parent_id) if section.parent_id else None
            parent_title = f" (under {parent.path} {parent.title})" if parent else ""
            out.append(f"- `{ref}` present{parent_title}: {_excerpt(section.text, 120)}")
    return out + [""]


def _forbidden_check(
    all_sections: dict[str, list[Section]], forbidden: list[str | tuple[str, frozenset[str]]], failures: list[str]
) -> list[str]:
    """The synthetic documents' notice is for the repository only: none of its sentences may reach
    a section the agent can retrieve. An entry is a phrase (checked in every document) or
    (phrase, doc_ids): a word that says a document is invented, checked only in the documents we
    wrote, since real documents are verbatim and may use it ("a journey made up of ...")."""
    entries = [(f, None) if isinstance(f, str) else f for f in forbidden]
    hits = [
        (s.section_id, f)
        for secs in all_sections.values() for s in secs for f, scope in entries
        if (scope is None or s.doc_id in scope) and f.lower() in " ".join(s.text.split()).lower()
    ]
    for sid, f in hits:
        failures.append(f"notice or fiction text in a section: {sid} contains {f[:50]!r}")
    n_all = sum(scope is None for _, scope in entries)
    return [
        "## Notice and fiction text kept out of sections",
        "",
        f"Checked {sum(len(v) for v in all_sections.values())} sections for {n_all} notice phrases, and the "
        f"synthetic documents for {len(entries) - n_all} fiction terms: "
        + ("**FOUND**, see failures" if hits else "none found"),
        "",
    ]


def render(
    built: list[DocResult], all_sections: dict[str, list[Section]], skipped: list[str],
    forbidden: list[str | tuple[str, frozenset[str]]] | None = None, stale: list[str] | None = None,
) -> Report:
    failures: list[str] = []
    body: list[str] = []
    for doc in built:
        body += _doc_section(doc, failures)
    body += _forbidden_check(all_sections, forbidden or [], failures)
    body += _notice_check(all_sections, failures)
    for group in COMPARE_GROUPS:
        body += _cross_group(all_sections, group)
    head = [
        "# Corpus build report",
        "",
        f"Built in this run: {', '.join(d.doc_id for d in built) or 'none'}. "
        f"Skipped (no parser yet): {', '.join(skipped) or 'none'}.",
        "",
    ] + ([f"Removed outputs of documents no longer in the manifest or the synthetic folder: {', '.join(stale)}.", ""]
         if stale else []) + [
        "**Result: " + ("FAIL**" if failures else "PASS**"),
        "",
    ]
    head += [f"- FAIL: {f}" for f in failures] + ([""] if failures else [])
    return Report(markdown="\n".join(head + body) + "\n", failures=failures)
