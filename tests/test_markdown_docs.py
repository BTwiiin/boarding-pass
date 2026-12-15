"""Synthetic Markdown documents: sections, and the notice kept out of them. Invented text only."""

import pytest

from boarding_pass.corpus.markdown_docs import forbidden_phrases, notice_sentences, parse_markdown
from boarding_pass.corpus.report import _forbidden_check
from boarding_pass.corpus.sections import assemble

DOC = """---
doc_id: tiny-fees
company: all
doc_type: fees
effective_date: 2026-01-01
status: final
---

# Tiny fees

> **INVENTED FOR THIS PROJECT – not the fees of anyone.** All amounts here are made up for a test
> and mean nothing.

## How to read

- Amounts are per **passenger**,
  per flight.
- Fees are paid online.

A note that wraps
over two lines.

## Bags

| id | item | EUR | notes |
|---|---|---|---|
| bag-small | Small bag | 10.00 | See `bag-big`. |
| bag-big | Big bag | 20.00 | |
"""


def write(tmp_path, text, name="tiny-fees.md"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_sections_rows_and_refs(tmp_path):
    doc = parse_markdown(write(tmp_path, DOC))
    d = {x.path: x for x in doc.drafts}
    assert list(d) == ["front", "how-to-read", "bags", "bag-small", "bag-big"]
    assert d["how-to-read"].text == (
        "How to read\n- Amounts are per passenger, per flight.\n- Fees are paid online.\nA note that wraps over two lines."
    )
    assert d["bag-small"].text == "bag-small: Small bag\nEUR: 10.00\nnotes: See `bag-big`."
    assert d["bag-big"].text == "bag-big: Big bag\nEUR: 20.00"  # empty cells are left out
    assert d["bag-small"].parent_path == "bags" and d["bag-small"].citation == "bag-small"
    assert d["bag-small"].refs == ["bag-big"] and d["bag-big"].refs == []
    assert doc.warnings == []


def test_notice_is_kept_out_of_every_section(tmp_path):
    doc = parse_markdown(write(tmp_path, DOC))
    assert doc.notice.startswith("INVENTED FOR THIS PROJECT")
    assert not any("INVENTED" in x.text or "made up" in x.text for x in doc.drafts)
    assert notice_sentences(doc.notice) == [
        "INVENTED FOR THIS PROJECT",
        "INVENTED FOR THIS PROJECT – not the fees of anyone.",
        "All amounts here are made up for a test and mean nothing.",
    ]


def test_notice_text_in_a_section_fails_the_build(tmp_path):
    leaky = DOC.replace("- Fees are paid online.", "- All amounts here are made up for a test and mean nothing.")
    doc = parse_markdown(write(tmp_path, leaky))
    _, sections = assemble("tiny-fees", "all", "fees", doc.drafts)
    failures = []
    _forbidden_check({"tiny-fees": sections}, notice_sentences(doc.notice), failures)
    assert failures == ["notice or fiction text in a section: tiny-fees#how-to-read contains 'All amounts here are made up for a test and mean n'"]


def test_layout_errors_are_refused(tmp_path):
    with pytest.raises(ValueError, match="no '> \\*\\*INVENTED FOR THIS PROJECT"):
        no_notice = "\n".join(l for l in DOC.splitlines() if not l.startswith(">"))
        parse_markdown(write(tmp_path, no_notice))
    with pytest.raises(ValueError, match="must equal the file name"):
        parse_markdown(write(tmp_path, DOC, name="other.md"))
    with pytest.raises(ValueError, match="no leading id column"):
        parse_markdown(write(tmp_path, DOC.replace("| id | item |", "| key | item |")))
    with pytest.raises(ValueError, match="has 3 cells"):
        parse_markdown(write(tmp_path, DOC.replace("| bag-big | Big bag | 20.00 | |", "| bag-big | Big bag | 20.00 |")))


# --- the build wiring: notices of every synthetic file, partial builds, stale outputs ---------

OTHER = DOC.replace("tiny-fees", "tiny-policy").replace("doc_type: fees", "doc_type: policy").replace(
    "not the fees of anyone.** All amounts here are made up for a test", "not the rules of anyone.** These rules exist only for a test"
).replace("and mean nothing.", "and bind nobody.")


def run_build(tmp_path, only=None):
    from boarding_pass.corpus.build import build
    from boarding_pass.corpus.manifest import COLUMNS

    private = tmp_path / "private"
    (private / "raw").mkdir(parents=True, exist_ok=True)
    (private / "id_terms.csv").write_text("term,slug\n", encoding="utf-8")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
    return build(manifest, private / "raw", private, only=only, synthetic_dir=tmp_path / "synthetic")


def synthetic(tmp_path, fees=DOC, policy=OTHER):
    folder = tmp_path / "synthetic"
    folder.mkdir(exist_ok=True)
    (folder / "tiny-fees.md").write_text(fees, encoding="utf-8")
    (folder / "tiny-policy.md").write_text(policy, encoding="utf-8")


def test_build_passes_and_checks_every_notice(tmp_path):
    synthetic(tmp_path)
    result = run_build(tmp_path)
    assert result.failures == [] and result.built == ["tiny-fees", "tiny-policy"]
    # marker + 2 sentences of each notice (every document); 7 fiction terms (synthetic documents)
    assert "for 5 notice phrases, and the synthetic documents for 7 fiction terms: none found" in (
        result.report_path.read_text()
    )


def test_partial_build_checks_the_other_files_notice(tmp_path):
    leak = "- These rules exist only for a test and bind nobody."
    synthetic(tmp_path, fees=DOC.replace("- Fees are paid online.", leak))
    result = run_build(tmp_path, only={"tiny-fees"})  # tiny-policy, whose notice leaked, is not built
    assert result.failures == [
        "notice or fiction text in a section: tiny-fees#how-to-read contains 'These rules exist only for a test and bind nobody.'"
    ]


def test_fiction_terms_fail_the_build(tmp_path):
    synthetic(tmp_path, fees=DOC.replace("- Fees are paid online.", "- This sheet stands in for the website."))
    assert run_build(tmp_path).failures == [
        "notice or fiction text in a section: tiny-fees#how-to-read contains 'stands in'"
    ]


def test_outputs_of_a_removed_document_are_dropped(tmp_path):
    synthetic(tmp_path)
    run_build(tmp_path)
    (tmp_path / "synthetic" / "tiny-policy.md").unlink()  # e.g. renamed
    result = run_build(tmp_path)
    private = tmp_path / "private"
    assert not (private / "sections" / "tiny-policy.parquet").exists()
    assert not (private / "text" / "tiny-policy.txt").exists()
    assert "Removed outputs of documents no longer in the manifest or the synthetic folder: tiny-policy." in (
        result.report_path.read_text()
    )
    import duckdb
    assert duckdb.sql(f"select distinct doc_id from '{private / 'sections.parquet'}'").fetchall() == [("tiny-fees",)]


def test_fiction_terms_are_not_checked_in_real_documents(tmp_path):
    synthetic(tmp_path)
    real = DOC.replace("tiny-fees", "real-law").replace("- Fees are paid online.", "- A journey made up of two flights.")
    _, real_sections = assemble("real-law", "eu", "law", parse_markdown(write(tmp_path, real, name="real-law.md")).drafts)
    leaky = DOC.replace("- Fees are paid online.", "- A journey made up of two flights.")
    _, fee_sections = assemble("tiny-fees", "all", "fees", parse_markdown(write(tmp_path, leaky)).drafts)
    failures = []
    _forbidden_check({"real-law": real_sections, "tiny-fees": fee_sections},
                     forbidden_phrases(tmp_path / "synthetic"), failures)
    assert failures == ["notice or fiction text in a section: tiny-fees#how-to-read contains 'made up'"]
