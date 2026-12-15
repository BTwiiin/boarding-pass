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
- Synthetic documents (`fees`, `support-policy`; first named `fees-synthetic`, `agent-policy-synthetic`) are committed Markdown in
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

## 2026-12-15: law parser, section-ID scheme v2 for `law` (frozen: eu261, uk261, reg2027, montreal)

Extraction (`extract_word_lines`):
- Lines are built from pdfplumber words with a 1 pt word-gap tolerance. These PDFs set words only
  ~2.9 pt apart, which pdfplumber's default (3 pt) merges into glued words.
- Two-column Official Journal pages (eu261, montreal): split at the page centre; a row with a word
  crossing a 16 pt gutter band is full width. Reading order: full-width rows in place, between them
  the left column, then the right column.
- Column margins: per document and per side, the most common left edge of body-size lines.
- Layout per document is stated in `LAW_LAYOUT` (build.py): columns, numbering style
  (`eurlex` "1." / "(a)", or `uk` "1" / indented "a"), and the header band searched for page
  furniture (8%; 11% for uk261, whose running header is five lines tall).
- Running headers are matched on digit-masked, sorted tokens (OJ headers swap sides on odd/even pages).

Cleaning (counted in the build report):
- EUR-Lex consolidation markers (lines with only `▼B`/`▼M1`, inline `►M1 … ◄`) are removed.
- legislation.gov.uk amendment markers (`F15` etc.) are removed by font (small bold superscript),
  together with the square brackets they open. Their annotation blocks are kept as sections.
- Footnotes (small print starting "(n)") and annotation blocks (small print starting "Textual
  Amendments", "Modifications etc.", …) become their own sections; a note ends at a page break
  unless the next line is an annotation item.
- Line-end hyphens: removed before a lower-case word, unless the document prints the same
  hyphenated compound whole on one line elsewhere (per document). Known leftover, kept verbatim:
  eu261 "closeby" (printed "close-" + "by" across a line; the whole form "close-by" appears only
  in another document).

Section paths (prefix `{doc_id}#`):
- `front`, `rec<n>` (recitals), `formula` (enacting formula), `ch<n>` (chapters, arabic number),
  `art<n>` (articles, incl. `art3a`), `art<n>.<p>` (paragraphs, incl. inserted `art3.1A`),
  points nested to any depth `art5.1.c.i`, `art2.o.a.i`; `signature`; `annex`, `annex/<slug>`
  (unnumbered annex headings); `fn<n>` (footnotes; `fn<n>-2` when numbering restarts);
  `<anchor>-notes` (annotation blocks, child of the article they follow).
- Points: a label continues the innermost open list that expects it (letters win, so "(i)" after
  "(h)" is a letter); otherwise "a"/"i" opens a nested list. In the `uk` style a nested letter list
  must be indented ≥ 25 pt beyond its parent's label (wrapped lines may start with the word "a").
- Closing clauses: text printed after a (nested) list that applies to the whole list belongs to
  the list's parent. Rule: after an item has ended (`.;:,—`, or `; or` / `, and`), a line that
  starts at the text position of an outer list level goes to that level's item; a line back on
  the column margin goes to the paragraph. A line holding only "or"/"and" stays with the item.
  The parent's text gets the clause on its own line, so in `text/{doc_id}.txt` it now comes
  before the parent's sub-sections (section texts are joined in order).
- Articles: a heading alone on its line; a forward jump of up to 2 is accepted and reported
  (reg2027 has no Article 4: deleted by Regulation 889/2002). The report fails the build if an
  expected article or a listed required section is missing.

## 2026-12-15: closing clauses, labels and citations, montreal effective date

- Same closing-clause rule for the GCCs: a sub-item has its number printed > 10 pt right of the
  clause margin and wraps right of the text column; an unnumbered line back on the text column
  after the item ended goes to the parent clause. Every move is listed in the build report.
  Found in all three GCCs: 1.2.2, 9.9.2.2, 13.1.25.4, 15.1.6.10, the dangerous-goods and
  special-items lists (gcc-uk numbers them 15.3.1.14 and 15.4.1.4) and 18.1.1.2; in gcc-uk
  also 12.2.5. Laws: eu261 6(1), 7(1), 7(2); uk261 3(1)(b), 7(1).
- Per-section corrections (`CLOSING_CLAUSE_CORRECTIONS` in build.py) where the layout cannot
  show the clause: uk261 7(2)(c) (clause on the same line as point c) and gcc-hu / gcc-mt 12.2.5
  (items printed on the clause margin, so the clause looks like a wrapped line). The build fails
  if a correction's phrase is not found exactly once.
- Layout differences kept as printed: eu261 prints "passengers shall be offered ..." in 6(1) on
  the margin, so its sub-points are 6(1)(i)-(iii); uk261 prints it inside point c, so they are
  6(1)(c)(i)-(iii).
- uk261 omitted paragraphs printed as "2 . . ." are sections (art1.2, art1.3, art16.3).
- New column `citation`, derived from the path: laws "Art. 6(1)(c)(iii)", "Art. 3(1A)",
  "Recital 7", "Chapter III", "Footnote 1 (2)", "Art. 7, annotations", "Annex, <title>"; GCC
  clauses by number ("17.2.2"), "Annex 4", "Definition: <TERM>". The report fails on an empty or
  duplicate citation within a document. `label` is now filled for every law section: the
  designation as printed ("Article 7", "1", "1A", "(c)" in EUR-Lex texts, "c" in uk261, "(7)"),
  or a name for unnumbered units ("Title and preamble", "Enacting formula", "Annotations").
- montreal effective_date 2004-06-28: entry into force for the EU, as stated in EUR-Lex (Court
  of Justice judgments; the Convention's general entry into force was 2003-11-04).
- Coverage below 100% for the EUR-Lex texts is the line-break hyphens removed when words are
  rejoined (eu261: 43 characters, all "-").

## 2026-12-15: product terms (frozen: subscription-terms), table rows, names kept out of IDs

- subscription-terms is parsed by the GCC parser with its own layout (`PRODUCT_TERMS_LAYOUT` in
  build.py): defined terms printed in Title Case ("First-Month Fee: ..."), clause headings bold at
  body size. GCC output is unchanged by these options.
- Closing clauses: the GCC rule also accepts a line starting where an enclosing clause's number is
  printed, left of the item's own number (5.4.1 here). Moves in this document: 5.4.1.8 -> 5.4.1,
  and the closing "in force from" line 8.3 -> 8.
- The blackout-dates table in 6.1 (ruled, pages 5-6) is read cell by cell with pdfplumber
  (`tables.py`): lines inside the table box are dropped from the clause text. The header row is a
  line of 6.1 (cells joined with " | "); each row is a child section `6.1/<slug of the first
  cell's first line>` (e.g. `6.1/poland`, citation "6.1, Poland"): first cell's lines joined by
  spaces, then the date cell's lines. A row whose first cell is empty continues the previous row
  across a page break. Cell text is verbatim; only the line order changes.
- Names kept out of section IDs and citations: the git-ignored data/private/id_terms.csv (term,
  slug) lists the airline's and product's names and the payment provider. A definition of a listed
  term gets the neutral slug and citation (`def/the-airline`, `def/payment-provider`); the build
  fails if any section ID or citation contains a listed term. The build also fails if the file is
  missing.
- The asterisk in the 6.1 table header is kept as printed; the document has no matching note.

## 2026-12-15: web pages (frozen: gcc-page, help-adding-baggage, help-checked-baggage)

Extraction (`html_pages.py`, BeautifulSoup with Python's built-in html.parser; rule-based,
verbatim). Selectors:
- Removed everywhere: `script, style, noscript, svg, template`.
- Page chrome removed from the content and counted in the report: `button`,
  `div.help-center-feedback`, `section.accordion-item__body__footer`, `nav`.
- Help pages: content root `main main div.self-service-helpcenter`, title
  `header.content__page-title h1`. Each top-level block of the root is one section: the untitled
  first block -> `intro` (with the page title as its first line); a block with a collapsible
  panel header (`div.accordion-header`) or an `h3` -> slug of that heading (e.g.
  `excess-baggage`), citation = the heading as printed. An untitled block after a headed one
  continues it. The block headed "Recommended topics" and everything after it are page chrome.
- Conditions page: content root `article#info`, title `h1`. One section per operating company,
  from each `h3`: path = the company code from the country in the heading (`hu`, `uk`, `mt`), so
  no company name reaches an ID; its list items are the versions and effective dates.
  The text block under the Hungary heading ("... not to enforce ...") is
  `notice-unenforced-clauses` (child of `hu`), with cross-document references to the clauses it
  cites (`gcc-hu#17.2.2`, `gcc-hu#17.2.5`, `gcc-hu#18.2.9`). Any other text block fails the build.
- Rendering: inline elements (links, bold) stay in their sentence; block elements and `<br>`
  start a new line; list items get "• " on their first line.
- The version-mismatch check now reads the clause numbers from the notice's references instead
  of a fixed list; a cited clause missing from the downloaded gcc-hu fails the build with
  "VERSION MISMATCH".
- Excluded by rule (`EXCLUDED_COMPANIES` in html_pages.py): the conditions page's block for the
  Abu Dhabi company (code `ad`), from its heading to the next company heading. Out of scope: the
  company ceased operations and the corpus has no gcc-ad document. Its lines are counted in the
  report, not kept. Text after the exclusion is still checked by the strict layout rules.
- Web pages have no effective date: their version is the download date, so `corpus freeze` does
  not warn about an empty effective_date for doc_type web_page.

## 2026-12-15: synthetic documents (fees, support-policy)

- Source: committed Markdown in data/public/synthetic/, not frozen raw files. Metadata comes from
  each file's front matter (doc_id = file name, company, doc_type `fees` / `policy`,
  effective_date, status); every build reads the current file. A status other than `final` is
  reported.
- The "INVENTED FOR THIS PROJECT" notice (the blockquote under the title) is required (a file
  without it is refused) and stays in the file for readers of the repository, but is never
  section text: inside the project the fee sheet and the policy are the airline's own documents.
  The build fails if any section of any document contains the marker, any sentence of any
  synthetic file's notice, or a word that says a document is invented (`FICTION_TERMS`:
  synthetic, invented, made up, fictional, this corpus, this project, stands in). The phrases
  are read from every synthetic file on every build, so a partial build (`--doc`) checks them too.
- Sections (`markdown_docs.py`): `front` (the title); each `##` heading -> slug of the heading,
  with its paragraphs and list items (Markdown soft-wrapped lines joined); each table row ->
  child section with path = the row's `id` (citation = the id). Row text: "<id>: <first cell>",
  then "<column>: <cell>" for each other non-empty cell. Emphasis markers are dropped, code spans
  kept. References: other row ids named in the text (e.g. "(idv-5)").
- The parser fails on a table without a leading `id` column or a row with the wrong number of
  cells. Every other line goes into the current section by construction, so there is no separate
  "nothing lost" check.
- doc_ids renamed before any task referenced them: `fees-synthetic` -> `fees`,
  `agent-policy-synthetic` -> `support-policy` (section IDs and chunk metadata would otherwise
  show "synthetic" to the agent). The folder and the notice still mark both as invented.
- Body text that told the reader the documents are invented was rewritten ("stands in for that
  page", "in this corpus", the fee sheet named by its doc_id). Policy esc-1(e) now reads "a fact
  that neither the customer nor the tools can provide" (it overlapped with asking for missing facts).
- Stale outputs: the build deletes sections/text/blocks files of any doc_id that is in neither the
  manifest nor the synthetic folder (e.g. after a rename), and lists them in the report, so they
  never reach sections.parquet.
- The fiction-term check is limited to the synthetic documents (notice sentences are still
  checked in every document): real documents are verbatim and may use those words
  (eu261-guidelines 2.1.3: "a connecting flight made up of a number of flights").

## 2026-12-15: interpretative guidelines (frozen: eu261-guidelines)

- Why: the text of EU261 gives compensation only for cancellation and denied boarding; the right
  to compensation for arrival 3+ hours late comes from Court rulings (Sturgeon). UK261 states it
  (Art. 6(3)); no EU document in the corpus did, so an EU261 delay rule had nothing to cite.
- Source: Commission Notice C/2024/5687 (OJ C, 25.9.2024), EUR-Lex PDF. It updates the 2016
  guidelines with rulings up to 2024 and also covers Regulation 2027/97 and the Montreal
  Convention. Not binding. New doc_type `guidance`, company `eu`, effective_date 2024-09-25.
- Parser (`guidance.py`, one column, `extract_word_lines`, band 0.08): masthead and title ->
  `front`; "TABLE OF CONTENTS" up to the first bold "1." heading is dropped and counted in the
  report (98 lines). Headings: "2." / "2.1." bold, "2.1.2." italic (recognised by its number at
  the margin; italics are not read), "A." ... "G." bold parts of a level-2 heading (only 4.4).
  A number opens a heading only if it is the valid next number. Wrapped headings: following
  lines close below that are bold (bold headings) or indented past the margin (level 3).
  Paragraphs: a gap of more than 14 pt, a list label ("—", "(a)", "a)", "(1)") or a page break
  after ".", ":" or ";" starts a new line; wrapped lines are joined (hyphen rule as for laws).
- Section-ID scheme for `guidance`: `front`, `1`, `2.1`, `2.1.2`, `4.4.b` (part B of 4.4;
  4.4.1-4.4.3 are its children), `fn76`. Citations: "Section 2.1.2", "Section 4.4 B",
  "Footnote 76", "Title".
- Footnotes are their own sections (as for laws). Their markers are printed like any "(n)"
  ("Article 5(3)"), so "(n)" counts as a marker only if n is the next footnote number in reading
  order; all 188 markers matched. References: footnote markers and "Section 5.3" / "Section E"
  inside the document. References to EU261 articles are not linked to eu261 sections.
- Result: 88 headings (same as the table of contents) + 188 footnotes; coverage 100%.
