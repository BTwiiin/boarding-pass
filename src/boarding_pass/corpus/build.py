"""Corpus build: verify the frozen inputs, parse each document, write the outputs and the report.

Outputs (all in the git-ignored data/private/):
  blocks/{doc_id}.jsonl    stage-1 lines with page, position and font size (for debugging)
  text/{doc_id}.txt        normalised document text; the coordinate system for char offsets
  sections/{doc_id}.parquet  that document's sections
  sections.parquet         all documents' sections combined
  build_report.md          the check report
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from boarding_pass.corpus import manifest, report
from boarding_pass.corpus.gcc import parse_gcc
from boarding_pass.corpus.law import STYLES, parse_law
from boarding_pass.corpus.pdf_lines import Extraction, extract_pdf_lines, extract_word_lines
from boarding_pass.corpus.sections import (
    SectionDraft,
    assemble,
    combine,
    move_closing_clause,
    read_sections,
    write_sections,
)

PARSERS = {"gcc", "law"}  # doc_types with a parser so far

# Layout of each legal text, stated explicitly (see docs/corpus_build_log.md):
#   columns: 2 for Official Journal pages; style: how paragraph/point numbers are printed;
#   band: top/bottom share of the page searched for running headers and footers.
LAW_LAYOUT = {
    "eu261": {"columns": 2, "style": "eurlex", "band": 0.08},
    "montreal": {"columns": 2, "style": "eurlex", "band": 0.08},
    "reg2027": {"columns": 1, "style": "eurlex", "band": 0.08},
    "uk261": {"columns": 1, "style": "uk", "band": 0.11},
}


# Per-section corrections, for closing clauses whose layout looks like the last item's own text
# (no layout rule can separate them). Each one is logged in docs/corpus_build_log.md and listed in
# the report; the build fails if its phrase is not found exactly once.
CLOSING_CLAUSE_CORRECTIONS = {
    # 7(2): "c by four hours, ..., the operating air carrier may reduce ... by 50 %." on one line.
    # The reduction applies to (a)-(c), as in eu261 where the clause is printed on its own line.
    "uk261": [("art7.2.c", "the operating air carrier may reduce the compensation")],
    # 12.2: the items are printed on the clause margin, so the closing paragraph looks like a wrap
    # of 12.2.5. It applies to every item, as in gcc-uk where the layout separates it.
    "gcc-hu": [("12.2.5", "We may take such measures as We deem necessary")],
    "gcc-mt": [("12.2.5", "We may take such measures as We deem necessary")],
}


def _corrections(doc_id: str, drafts: list[SectionDraft]) -> list[str]:
    return [move_closing_clause(drafts, path, phrase) for path, phrase in CLOSING_CLAUSE_CORRECTIONS.get(doc_id, [])]


def _moves_block(moves: list[str], corrections: list[str]) -> list[str]:
    out = []
    if moves:
        out += ["**Closing clauses moved to the parent section (layout rule; check each):**", ""]
        out += [f"- {m}" for m in moves] + [""]
    if corrections:
        out += ["**Per-section corrections (CLOSING_CLAUSE_CORRECTIONS):**", ""]
        out += [f"- {c}" for c in corrections] + [""]
    return out


@dataclass
class BuildResult:
    built: list[str]
    skipped: list[str]
    failures: list[str]
    report_path: Path


def build(manifest_path: Path, raw_dir: Path, out_dir: Path, only: set[str] | None = None) -> BuildResult:
    rows = manifest.read_manifest(manifest_path)
    selected = [r for r in rows if only is None or r.doc_id in only]
    skipped = [r.doc_id for r in selected if r.doc_type not in PARSERS]
    to_build = {r.doc_id for r in selected if r.doc_type in PARSERS}
    if only is not None:
        to_build |= only - {r.doc_id for r in rows}  # unknown IDs: let verify() report them
    rows = manifest.verify(manifest_path, raw_dir, only=to_build) if to_build else []

    for sub in ("blocks", "text", "sections"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)

    built: list[report.DocResult] = []
    for row in rows:
        extraction, drafts, extra = _parse(row, raw_dir)
        doc_text, sections = assemble(row.doc_id, row.company, row.doc_type, drafts)

        with (out_dir / "blocks" / f"{row.doc_id}.jsonl").open("w", encoding="utf-8") as f:
            for line in extraction.lines:
                f.write(json.dumps(asdict(line), ensure_ascii=False) + "\n")
        (out_dir / "text" / f"{row.doc_id}.txt").write_text(doc_text, encoding="utf-8")
        write_sections(sections, out_dir / "sections" / f"{row.doc_id}.parquet")
        built.append(report.DocResult(row.doc_id, row.effective_date, extraction, sections, **extra))

    per_doc = sorted((out_dir / "sections").glob("*.parquet"))
    combine(per_doc, out_dir / "sections.parquet")
    all_sections: dict[str, list] = {}
    for section in read_sections(per_doc):
        all_sections.setdefault(section.doc_id, []).append(section)

    rendered = report.render(built, all_sections, skipped)
    report_path = out_dir / "build_report.md"
    report_path.write_text(rendered.markdown, encoding="utf-8")
    return BuildResult([d.doc_id for d in built], skipped, rendered.failures, report_path)


def _parse(row: manifest.ManifestRow, raw_dir: Path) -> tuple[Extraction, list[SectionDraft], dict]:
    """Run the parser for the row's doc_type. Returns extraction, drafts, extra report fields."""
    path = raw_dir / row.filename
    if row.doc_type == "gcc":
        extraction = extract_pdf_lines(path)
        parsed = parse_gcc(extraction.lines, extraction.body_size)
        corrections = _corrections(row.doc_id, parsed.drafts)
        by_path = {d.path: d for d in parsed.drafts}
        extra = {
            "warnings": parsed.warnings,
            "extra_rows": [
                ("Defined terms (own sections)", str(sum(d.path.startswith("def/") for d in parsed.drafts))),
                ("Titles inferred from a short body-size line", str(len(parsed.shape_titles))),
            ],
            "extra_blocks": ([
                "**Titles inferred from line shape** (body-size line, short, title-like): "
                + "; ".join(f"{p} {by_path[p].title}" for p in parsed.shape_titles),
                "",
            ] if parsed.shape_titles else []) + _moves_block(parsed.moves, corrections),
        }
        return extraction, parsed.drafts, extra

    if row.doc_type == "law":
        if row.doc_id not in LAW_LAYOUT:
            raise ValueError(f"{row.doc_id}: no layout in LAW_LAYOUT; add one before building")
        layout = LAW_LAYOUT[row.doc_id]
        extraction = extract_word_lines(path, columns=layout["columns"], band=layout["band"])
        parsed = parse_law(extraction.lines, extraction.body_size, STYLES[layout["style"]])
        corrections = _corrections(row.doc_id, parsed.drafts)
        kinds = {
            "articles": sum(d.path.startswith("art") and "." not in d.path and "-" not in d.path for d in parsed.drafts),
            "paragraphs": sum(d.path.startswith("art") and d.path.count(".") == 1 for d in parsed.drafts),
            "points / sub-points": sum(d.path.startswith("art") and d.path.count(".") >= 2 for d in parsed.drafts),
            "recitals": sum(d.path.startswith("rec") for d in parsed.drafts),
            "chapters": sum(d.path.startswith("ch") for d in parsed.drafts),
            "footnotes": sum(d.path.startswith("fn") for d in parsed.drafts),
            "annotation blocks": sum(d.path.endswith("-notes") for d in parsed.drafts),
        }
        st = parsed.stats
        extra = {
            "warnings": parsed.warnings,
            "source_chars": parsed.source_chars,
            "extra_rows": [
                ("Layout", f"{layout['columns']} column(s), numbering style {layout['style']}"),
                ("Units", ", ".join(f"{k} {v}" for k, v in kinds.items() if v)),
                ("Consolidation markers removed", f"{st.marker_lines} marker lines, {st.inline_markers} inline"),
                ("Amendment markers removed", f"{st.amendment_markers} (with {st.amendment_brackets} bracket pairs)"),
            ],
            "extra_blocks": [
                "**Article titles:** "
                + "; ".join(f"{p} {t or '(no title)'}" for p, t in parsed.article_titles.items()),
                "",
            ] + _moves_block(parsed.moves, corrections),
        }
        return extraction, parsed.drafts, extra

    raise ValueError(f"{row.doc_id}: no parser for doc_type {row.doc_type}")
