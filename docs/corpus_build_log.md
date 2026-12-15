# Corpus build log

Decisions about building the corpus: section-ID scheme changes, parser choices, fallbacks and
re-downloads. Decisions only: this file never contains document text.

Section IDs may change until the first task references one. After that they are frozen, and any
change needs a migration of every file that references them.

## 2026-12-14: section-ID scheme v1

- Format: `{doc_id}#{section_path}`.
- `gcc`: clause numbers as written, e.g. `gcc-hu#17.2.2`.
- `law`: `art7`, `art7.1`, `art7.1.a`, `rec15`, `annex1`; Montreal: the Council decision's own parts
  as `montreal#decision-…`, the Convention's articles as `montreal#art19`.
- `web_page`, `product_terms`: path from heading text, e.g. `help-baggage#cabin-baggage/size-limits`.
- `fees`: one section per fee row or row group, e.g. `fees#checked-bag-20kg`.
- `gcc-page`: the notice about clauses 17.2.2, 17.2.5 and 18.2.9 of the Hungary conditions is its own
  section, `gcc-page#notice-unenforced-clauses`, with `refs` to those three `gcc-hu` clauses.
- Extractor: pdfplumber for every document. Docling is a per-document fallback only, recorded here.

## 2026-12-15: inputs, renames, extractors

- Raw files are named `{doc_id}.{ext}` (`.pdf` or `.html`); the manifest's `source_filename` keeps
  the name the file had when downloaded.
- `montreal` is now the Convention text itself (OJ L 194, p. 39–49), so its IDs are `montreal#art19`
  etc.; the `decision-…` IDs from v1 are dropped.
- `uk261` added (doc_type `law`), same scheme as `eu261` (`uk261#art7.1`). Its legislation.gov.uk
  PDF carries amendment markers (`F7` etc.); the law parser strips them.
- `reg2027`: no file yet (consolidated version still to be downloaded); row removed from the manifest.
- Web pages (`gcc-page`, `help-adding-baggage`, `help-checked-baggage`): the frozen raw file is the
  saved HTML; the browser's `_files/` folders are ignored. Main content is extracted with
  BeautifulSoup, rule-based and verbatim. Selectors are logged here when that parser is written.
- Synthetic documents (`fees-synthetic`, `agent-policy-synthetic`) are committed Markdown in
  `data/public/synthetic/`, outside the manifest; section IDs come from their `id` column.

## 2026-12-15: section-ID scheme v2 for `gcc` (frozen inputs: gcc-hu, gcc-uk, gcc-mt)

- Clause paths as printed: `gcc-hu#17.2.2`. A numbered line becomes a clause only if its number is a
  valid next number (first child, next sibling, or an ancestor's next sibling); others stay text and
  are listed in the build report. Exception: a child numbered `.2` directly after its parent is
  accepted with a note, because all three GCCs print `23.2.1` then `23.2.1.2` (no `23.2.1.1`).
- `front`: text before clause 1 (cover page).
- `def/<slug>`: each defined term in the definitions clause (clause 2) is its own section, child of
  clause 2; slug = term lower-cased, non-alphanumerics → `-` (e.g. `gcc-hu#def/checked-baggage`).
  Reason: clause 2 is ~11,000 characters otherwise, far above any chunk size.
- `annex`, `annex.N`: the annex restarts numbering at 1, so it gets its own namespace
  (e.g. `gcc-hu#annex.4`).
- Titles: lines printed above body size are headings. Some GCCs print second-level headings at body
  size, so a short, title-like numbered line also counts as a title unless the next line starts in
  lower case (a wrapped sentence). Every inferred title is listed in the build report.
- Page furniture: only bare page numbers were found and removed (no running headers/footers).

## 2026-12-15: anonymity, reg2027, subscription terms

- The airline is not named in any committed file. Original download names are kept only in the
  git-ignored `data/private/raw_sources.csv`; the committed manifest has no `source_filename`.
- The product-terms document is now `subscription-terms` (its earlier doc_id was the product's name).
- `reg2027` added: the EUR-Lex consolidated text dated 30.05.2002, which includes the amendments of
  Regulation 889/2002. Same ID scheme as the other laws. Its extraction glues some words
  together (missing spaces), like eu261; the law parser has to handle this.
- The cross-GCC comparison masks operating-company names with a generic pattern
  (capitalised words + HU/UK/MT country + legal form); results unchanged.
