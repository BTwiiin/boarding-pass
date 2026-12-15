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
from collections import Counter
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from boarding_pass.corpus import id_terms, manifest, report
from boarding_pass.corpus import guidance, html_pages, markdown_docs
from boarding_pass.corpus.gcc import DEF_TERM_RE, TITLE_TERM_RE, parse_gcc, slugify
from boarding_pass.corpus.law import STYLES, parse_law
from boarding_pass.corpus.pdf_lines import Extraction, Line, extract_pdf_lines, extract_word_lines
from boarding_pass.corpus.tables import inside, read_table
from boarding_pass.corpus.sections import (
    SectionDraft,
    assemble,
    combine,
    move_closing_clause,
    read_sections,
    write_sections,
)

PARSERS = {"gcc", "law", "product_terms", "web_page", "fees", "policy", "guidance"}  # doc_types with a parser so far
SYNTHETIC_DIR = Path("data/public/synthetic")
MARKDOWN_TYPES = {"fees", "policy"}  # doc_types written as Markdown (synthetic documents)

# Layout of each legal text, stated explicitly (see docs/corpus_build_log.md):
#   columns: 2 for Official Journal pages; style: how paragraph/point numbers are printed;
#   band: top/bottom share of the page searched for running headers and footers.
LAW_LAYOUT = {
    "eu261": {"columns": 2, "style": "eurlex", "band": 0.08},
    "montreal": {"columns": 2, "style": "eurlex", "band": 0.08},
    "reg2027": {"columns": 1, "style": "eurlex", "band": 0.08},
    "uk261": {"columns": 1, "style": "uk", "band": 0.11},
}

# Interpretative guidelines (Official Journal C series, one column; see guidance.py).
GUIDANCE_LAYOUT = {
    "eu261-guidelines": {"columns": 1, "band": 0.08},
}


# Product terms use the GCC parser (numbered clauses), with their own layout:
#   def_terms "title": defined terms printed in Title Case ("First-Month Fee: ...");
#   bold_headings: clause headings are bold body-size lines;
#   tables: ruled tables read cell by cell; each row becomes a child section of `anchor`
#   (path "<anchor>/<slug of the row's first line>"), the header row a line in the anchor's text.
PRODUCT_TERMS_LAYOUT = {
    "subscription-terms": {
        "def_terms": "title",
        "bold_headings": True,
        "tables": [{"pages": [5, 6], "anchor": "6.1"}],
    },
}

# Saved web pages: which page layout each one has (see html_pages.py).
WEB_PAGE_LAYOUT = {
    "gcc-page": "conditions",
    "help-adding-baggage": "help",
    "help-checked-baggage": "help",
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


def build(
    manifest_path: Path, raw_dir: Path, out_dir: Path, only: set[str] | None = None,
    synthetic_dir: Path = SYNTHETIC_DIR,
) -> BuildResult:
    rows = manifest.read_manifest(manifest_path)
    # Synthetic documents are committed Markdown, not frozen raw files: their metadata is their
    # front matter, and they are always rebuilt from the current file.
    synthetic = {p.stem: p for p in sorted(synthetic_dir.glob("*.md"))}
    selected = [r for r in rows if only is None or r.doc_id in only]
    skipped = [r.doc_id for r in selected if r.doc_type not in PARSERS]
    to_build = {r.doc_id for r in selected if r.doc_type in PARSERS}
    if only is not None:
        to_build |= only - {r.doc_id for r in rows} - set(synthetic)  # unknown IDs: verify() reports them
    rows = manifest.verify(manifest_path, raw_dir, only=to_build) if to_build else []
    rows += [_synthetic_row(path) for doc_id, path in synthetic.items() if only is None or doc_id in only]

    for sub in ("blocks", "text", "sections"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)

    terms = id_terms.load(raw_dir.parent / "id_terms.csv") if rows else []
    built: list[report.DocResult] = []
    for row in rows:
        extraction, drafts, extra = _parse(row, raw_dir)
        renamed = id_terms.rename_definitions(drafts, terms)
        doc_text, sections = assemble(row.doc_id, row.company, row.doc_type, drafts)
        denied = id_terms.denied([v for s in sections for v in (s.section_id, s.citation)], terms)
        extra.setdefault("extra_rows", []).append(("Definition IDs given a neutral slug", str(len(renamed))))
        if denied:
            extra["failures"] = [f"section IDs or citations contain a name listed in id_terms.csv: {denied}"]

        with (out_dir / "blocks" / f"{row.doc_id}.jsonl").open("w", encoding="utf-8") as f:
            for line in extraction.lines:
                f.write(json.dumps(asdict(line), ensure_ascii=False) + "\n")
        (out_dir / "text" / f"{row.doc_id}.txt").write_text(doc_text, encoding="utf-8")
        write_sections(sections, out_dir / "sections" / f"{row.doc_id}.parquet")
        built.append(report.DocResult(row.doc_id, row.effective_date, extraction, sections, **extra))

    # Outputs of documents that no longer exist (e.g. a renamed doc_id) must not reach sections.parquet.
    known = {r.doc_id for r in manifest.read_manifest(manifest_path)} | set(synthetic)
    stale = sorted(p.stem for p in (out_dir / "sections").glob("*.parquet") if p.stem not in known)
    for doc_id in stale:
        for f in (out_dir / "sections" / f"{doc_id}.parquet", out_dir / "text" / f"{doc_id}.txt",
                  out_dir / "blocks" / f"{doc_id}.jsonl"):
            f.unlink(missing_ok=True)

    per_doc = sorted((out_dir / "sections").glob("*.parquet"))
    combine(per_doc, out_dir / "sections.parquet")
    all_sections: dict[str, list] = {}
    for section in read_sections(per_doc):
        all_sections.setdefault(section.doc_id, []).append(section)

    forbidden = markdown_docs.forbidden_phrases(synthetic_dir)
    rendered = report.render(built, all_sections, skipped, forbidden, stale)
    report_path = out_dir / "build_report.md"
    report_path.write_text(rendered.markdown, encoding="utf-8")
    return BuildResult([d.doc_id for d in built], skipped, rendered.failures, report_path)


def _synthetic_row(path: Path) -> manifest.ManifestRow:
    meta, _ = markdown_docs.read_front_matter(path)
    if meta["doc_type"] not in MARKDOWN_TYPES:
        raise ValueError(f"{path.name}: doc_type {meta['doc_type']!r} is not a Markdown type {sorted(MARKDOWN_TYPES)}")
    return manifest.ManifestRow(
        doc_id=meta["doc_id"], filename=str(path), company=meta["company"], doc_type=meta["doc_type"],
        download_date="", effective_date=meta["effective_date"], sha256="", notes=f"status: {meta['status']}",
    )


def _parse(row: manifest.ManifestRow, raw_dir: Path) -> tuple[Extraction, list[SectionDraft], dict]:
    """Run the parser for the row's doc_type. Returns extraction, drafts, extra report fields."""
    path = raw_dir / row.filename
    if row.doc_type in MARKDOWN_TYPES:
        doc = markdown_docs.parse_markdown(Path(row.filename))
        lines = [Line(page=1, top=float(i), x0=0.0, size=0.0, bold=False, text=t) for i, t in enumerate(doc.lines)]
        chars = sum(len(t) for t in doc.lines)
        extraction = Extraction(lines, Counter({"notice (header block, kept out of sections)": 1}), 1, 0.0, 0,
                                chars + len(doc.notice), len(doc.notice))
        extra = {
            "warnings": doc.warnings,
            "extra_rows": [
                ("Source", f"Markdown, synthetic ({row.notes})"),
                ("Table rows (own sections)", str(sum(d.level == 2 for d in doc.drafts))),
            ],
        }
        return extraction, doc.drafts, extra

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

    if row.doc_type == "guidance":
        if row.doc_id not in GUIDANCE_LAYOUT:
            raise ValueError(f"{row.doc_id}: no layout in GUIDANCE_LAYOUT; add one before building")
        layout = GUIDANCE_LAYOUT[row.doc_id]
        extraction = extract_word_lines(path, columns=layout["columns"], band=layout["band"])
        parsed = guidance.parse_guidance(extraction.lines, extraction.body_size)
        removed = extraction.removed.copy()
        removed["table of contents (pages 1-3, dropped)"] = parsed.toc_lines
        extraction = replace(extraction, removed=removed, chars_removed=extraction.chars_removed + parsed.toc_chars)
        n_fn = sum(d.path.startswith("fn") for d in parsed.drafts)
        extra = {
            "warnings": parsed.warnings,
            "source_chars": parsed.source_chars,
            "extra_rows": [
                ("Layout", f"{layout['columns']} column(s), numbered headings (guidance.py)"),
                ("Headings (sections)", str(sum(not d.path.startswith("fn") and d.path != "front" for d in parsed.drafts))),
                ("Footnotes (own sections)", str(n_fn)),
                ("Footnote markers matched in the text", f"{parsed.footnote_markers} of {n_fn}"),
            ],
        }
        return extraction, parsed.drafts, extra

    if row.doc_type == "product_terms":
        if row.doc_id not in PRODUCT_TERMS_LAYOUT:
            raise ValueError(f"{row.doc_id}: no layout in PRODUCT_TERMS_LAYOUT; add one before building")
        layout = PRODUCT_TERMS_LAYOUT[row.doc_id]
        extraction = extract_pdf_lines(path)
        tables = [(spec["anchor"], read_table(path, spec["pages"])) for spec in layout.get("tables", [])]
        lines = [l for l in extraction.lines if not any(inside(l, t) for _, t in tables)]
        parsed = parse_gcc(
            lines,
            extraction.body_size,
            TITLE_TERM_RE if layout.get("def_terms") == "title" else DEF_TERM_RE,
            bold_headings=layout.get("bold_headings", False),
        )
        drafts = parsed.drafts
        row_counts = []
        for anchor, table in tables:
            drafts = _insert_table(drafts, anchor, table)
            row_counts.append(f"{anchor}: {len(table.rows)} rows on pages {[p for p, _ in table.boxes]}")
        corrections = _corrections(row.doc_id, drafts)
        table_chars = sum(len("".join(c.split())) for _, t in tables for r in [t.header] + [x.cells for x in t.rows] for c in r)
        extra = {
            "warnings": parsed.warnings,
            "source_chars": sum(len("".join(l.text.split())) for l in lines) + table_chars,
            "extra_rows": [
                ("Defined terms (own sections)", str(sum(d.path.startswith("def/") for d in drafts))),
                ("Tables read cell by cell", "; ".join(row_counts) or "none"),
            ],
            "extra_blocks": _moves_block(parsed.moves, corrections),
        }
        return extraction, drafts, extra

    if row.doc_type == "web_page":
        if row.doc_id not in WEB_PAGE_LAYOUT:
            raise ValueError(f"{row.doc_id}: no layout in WEB_PAGE_LAYOUT; add one before building")
        soup = html_pages.load(path)
        layout = WEB_PAGE_LAYOUT[row.doc_id]
        parsed = html_pages.parse_conditions_page(soup) if layout == "conditions" else html_pages.parse_help_page(soup)
        lines = [Line(page=1, top=float(i), x0=0.0, size=0.0, bold=False, text=t) for i, t in enumerate(parsed.lines)]
        kept = sum(len(t) for t in parsed.lines)
        chrome = sum(len(k) * n for k, n in parsed.removed.items())
        extraction = Extraction(lines, parsed.removed, 1, 0.0, 0, kept + chrome, chrome)
        extra = {
            "warnings": parsed.warnings,
            "extra_rows": [("Layout", f"web page, {layout} (selectors in html_pages.py)")],
        }
        return extraction, parsed.drafts, extra

    raise ValueError(f"{row.doc_id}: no parser for doc_type {row.doc_type}")


def _insert_table(drafts: list[SectionDraft], anchor: str, table) -> list[SectionDraft]:
    """Header row -> a line of the anchor clause; each row -> a child section after the anchor's
    own sub-sections. Row text: first cell's lines joined by spaces, then the other cells' lines."""
    by_path = {d.path: d for d in drafts}
    if anchor not in by_path:
        raise ValueError(f"table anchor '{anchor}' not found")
    parent = by_path[anchor]
    parent.text += "\n" + " | ".join(" ".join(c.split("\n")) for c in table.header)
    rows = []
    for r in table.rows:
        name = r.cells[0].split("\n", 1)[0].rstrip(";:, ")
        rows.append(
            SectionDraft(
                path=f"{anchor}/{slugify(name)}",
                parent_path=anchor,
                level=parent.level + 1,
                label=name,
                title=name,
                text="\n".join([" ".join(r.cells[0].split("\n"))] + [c for c in r.cells[1:] if c]),
                pages=r.pages,
                citation=f"{anchor}, {name}",
            )
        )
    i = drafts.index(parent) + 1
    while i < len(drafts) and (drafts[i].path.startswith(anchor + ".") or drafts[i].path.startswith(anchor + "/")):
        i += 1
    return drafts[:i] + rows + drafts[i:]
