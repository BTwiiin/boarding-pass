"""Tests for the corpus manifest. Uses invented files only: no real documents in tests/."""

from pathlib import Path

import pytest

from boarding_pass.cli import main
from boarding_pass.corpus.manifest import (
    COLUMNS,
    ManifestError,
    ManifestRow,
    freeze,
    read_manifest,
    verify,
    write_manifest,
)


def make_row(doc_id: str, **overrides: str) -> ManifestRow:
    values = dict(
        doc_id=doc_id,
        filename=f"{doc_id}.pdf",
        company="hu",
        doc_type="gcc",
        download_date="2026-12-14",
        effective_date="2026-11-01",
        sha256="",
        notes="",
    )
    values.update(overrides)
    return ManifestRow(**values)


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[Path, Path]:
    """A manifest with two rows and their (fake) files."""
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "doc-a.pdf").write_bytes(b"%PDF-invented A")
    (raw / "doc-b.pdf").write_bytes(b"%PDF-invented B")
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [make_row("doc-a"), make_row("doc-b", notes="has, a comma")])
    return manifest, raw


def test_freeze_fills_hashes_once(corpus):
    manifest, raw = corpus
    result = freeze(manifest, raw)
    assert result.newly_frozen == ["doc-a", "doc-b"]
    rows = read_manifest(manifest)
    assert all(len(r.sha256) == 64 for r in rows)
    assert rows[1].notes == "has, a comma"  # survives the CSV round trip

    before = manifest.read_bytes()
    again = freeze(manifest, raw)
    assert again.newly_frozen == [] and again.already_frozen == ["doc-a", "doc-b"]
    assert manifest.read_bytes() == before  # second freeze changes nothing


def test_freeze_refuses_changed_file_and_writes_nothing(corpus):
    manifest, raw = corpus
    freeze(manifest, raw)
    (raw / "doc-a.pdf").write_bytes(b"%PDF-re-downloaded")
    before = manifest.read_bytes()
    with pytest.raises(ManifestError, match="differs from its frozen hash"):
        freeze(manifest, raw)
    assert manifest.read_bytes() == before


def test_all_validation_problems_reported_together(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    manifest = tmp_path / "manifest.csv"
    write_manifest(
        manifest,
        [
            make_row("Bad_ID", company="xx", doc_type="memo", download_date="14.12.2026"),
            make_row("dup"),
            make_row("dup", filename="other.pdf", effective_date="soon"),
        ],
    )
    with pytest.raises(ManifestError) as err:
        freeze(manifest, raw)
    text = str(err.value)
    for expected in ("doc_id must be", "company must be", "doc_type must be",
                     "download_date must be", "duplicate doc_id", "effective_date must be",
                     "filename must be one of ['dup.html', 'dup.pdf']"):
        assert expected in text


def test_missing_and_unlisted_files(corpus):
    manifest, raw = corpus
    (raw / "doc-b.pdf").unlink()
    (raw / "stray.pdf").write_bytes(b"%PDF-stray")
    (raw / ".DS_Store").write_bytes(b"")  # macOS clutter is ignored
    (raw / "Saved Page_files").mkdir()  # a browser's assets folder is ignored
    with pytest.raises(ManifestError) as err:
        freeze(manifest, raw)
    assert "doc-b: file not found" in str(err.value)
    assert "stray.pdf: in the raw folder but not in the manifest" in str(err.value)
    assert ".DS_Store" not in str(err.value)
    assert "_files" not in str(err.value)


def test_html_raw_file_is_accepted(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "help-page.html").write_text("<html>invented</html>")
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [make_row("help-page", filename="help-page.html", doc_type="web_page", effective_date="")])
    result = freeze(manifest, raw)
    assert result.newly_frozen == ["help-page"]
    assert result.warnings == []  # a web page has no effective date: its download date is its version


def test_partial_freeze_only_hashes_selected_docs(corpus):
    manifest, raw = corpus
    (raw / "doc-b.pdf").unlink()  # doc-b still pending: allowed when not selected
    result = freeze(manifest, raw, only={"doc-a"})
    assert result.newly_frozen == ["doc-a"]
    rows = {r.doc_id: r for r in read_manifest(manifest)}
    assert rows["doc-a"].sha256 and not rows["doc-b"].sha256
    assert [r.doc_id for r in verify(manifest, raw, only={"doc-a"})] == ["doc-a"]
    with pytest.raises(ManifestError, match="no such doc_id"):
        freeze(manifest, raw, only={"doc-z"})


def test_empty_effective_date_is_only_a_warning(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "faq.pdf").write_bytes(b"%PDF-invented")
    manifest = tmp_path / "manifest.csv"
    write_manifest(manifest, [make_row("faq", effective_date="")])
    result = freeze(manifest, raw)
    assert result.newly_frozen == ["faq"]
    assert result.warnings == ["faq: effective_date is empty"]


def test_verify_requires_frozen_and_matching(corpus):
    manifest, raw = corpus
    with pytest.raises(ManifestError, match="not frozen yet"):
        verify(manifest, raw)
    freeze(manifest, raw)
    assert [r.doc_id for r in verify(manifest, raw)] == ["doc-a", "doc-b"]
    (raw / "doc-b.pdf").write_bytes(b"%PDF-changed")
    with pytest.raises(ManifestError, match="doc-b: file differs"):
        verify(manifest, raw)


def test_wrong_header_is_rejected(tmp_path):
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("doc_id,filename\nx,x.pdf\n")
    with pytest.raises(ManifestError, match="header must be exactly"):
        read_manifest(manifest)


def test_committed_manifest_has_the_agreed_columns():
    rows = read_manifest(Path(__file__).parents[1] / "data" / "corpus_manifest.csv")
    assert {r.doc_id for r in rows} >= {"gcc-hu", "gcc-uk", "gcc-mt", "gcc-page", "eu261"}
    assert "gcc-ad" not in {r.doc_id for r in rows}
    assert COLUMNS[-1] == "notes"


def test_cli_freeze_exit_codes(corpus, capsys):
    manifest, raw = corpus
    args = ["corpus", "freeze", "--manifest", str(manifest), "--raw-dir", str(raw)]
    assert main(args) == 0
    assert "frozen   doc-a" in capsys.readouterr().out
    (raw / "doc-a.pdf").write_bytes(b"%PDF-changed")
    assert main(args) == 1
    assert "manifest left unchanged" in capsys.readouterr().err
