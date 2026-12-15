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
from boarding_pass.corpus.pdf_lines import extract_pdf_lines
from boarding_pass.corpus.sections import assemble, combine, read_sections, write_sections

PARSERS = {"gcc"}  # doc_types with a parser so far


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
        extraction = extract_pdf_lines(raw_dir / row.filename)
        parsed = parse_gcc(extraction.lines, extraction.body_size)
        doc_text, sections = assemble(row.doc_id, row.company, row.doc_type, parsed.drafts)

        with (out_dir / "blocks" / f"{row.doc_id}.jsonl").open("w", encoding="utf-8") as f:
            for line in extraction.lines:
                f.write(json.dumps(asdict(line), ensure_ascii=False) + "\n")
        (out_dir / "text" / f"{row.doc_id}.txt").write_text(doc_text, encoding="utf-8")
        write_sections(sections, out_dir / "sections" / f"{row.doc_id}.parquet")
        built.append(
            report.DocResult(row.doc_id, row.effective_date, extraction, sections, parsed.warnings, parsed.shape_titles)
        )

    per_doc = sorted((out_dir / "sections").glob("*.parquet"))
    combine(per_doc, out_dir / "sections.parquet")
    all_sections: dict[str, list] = {}
    for section in read_sections(per_doc):
        all_sections.setdefault(section.doc_id, []).append(section)

    rendered = report.render(built, all_sections, skipped)
    report_path = out_dir / "build_report.md"
    report_path.write_text(rendered.markdown, encoding="utf-8")
    return BuildResult([d.doc_id for d in built], skipped, rendered.failures, report_path)
