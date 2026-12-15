"""Law parser tests. All text is invented; no document text appears here."""

from boarding_pass.corpus.law import EURLEX, UK_LEGISLATION, clean_lines, find_refs, join_text, parse_law
from boarding_pass.corpus.pdf_lines import MARKER_SENTINEL, Line

BODY = 10.0
_top = iter(range(100, 100000, 12))


def L(text, x0=40.0, size=BODY, bold=False, page=1, x1=None, col=(40.0, 280.0), gap=False):
    """A line in a column from x=40 to x=280; x1 defaults to a full-width line.
    gap=True leaves an empty line's worth of space above it (as before a heading)."""
    if gap:
        next(_top)
    return Line(page=page, top=float(next(_top)), x0=x0, size=size, bold=bold, text=text,
                x1=x1 if x1 is not None else col[1], col_x0=col[0], col_x1=col[1])


def paths(parsed):
    return [d.path for d in parsed.drafts]


def by_path(parsed):
    return {d.path: d for d in parsed.drafts}


def eu_doc():
    return [
        L("REGULATION OF THE INVENTED COUNCIL", x0=80, x1=240, bold=True),
        L("Whereas:"),
        L("(1) Travellers deserve clear rules for late"),
        L("trains, explained in plain words."),
        L("(1) Invented Journal C 1, p. 1.", size=8.5),  # footnote at the bottom of the column
        L("(2) Rules should be fair."),
        L("HAVE ADOPTED THIS REGULATION:"),
        L("Article 1", x0=140, x1=180),
        L("Definitions", x0=130, x1=190, bold=True),
        L("For the purposes of this Regulation:"),
        L("(a) 'train' means a vehicle;"),
        L("(b) 'late' means after the time;"),
        L("(c) 'station' means a stop;"),
        L("(d) 'ticket' means a document;"),
        L("(e) 'fare' means a price;"),
        L("(f) 'route' means a path;"),
        L("(g) 'seat' means a place;"),
        L("(h) 'guard' means staff;"),
        L("(i) 'platform' means a raised floor."),  # the letter i, not a roman numeral
        L("Article 2", x0=140, x1=180),
        L("Refunds", x0=140, x1=180, bold=True),
        L("1. Travellers shall be refunded:"),
        L("(a) in full, unless"),
        L("(i) they were told in advance; or"),
        L("(ii) they travelled anyway;"),
        L("(b) within seven days, see Article 1(i) and Article 9 of"),
        L("Directive 1/2000.", x0=55),
        L("Refunds are paid in money."),  # back on the margin after the list: paragraph text
        L("2. Infringe-"),
        L("ments are reported; re-"),
        L("booking is free, as re-booking always is."),
        L("Done at Nowhere, 1 January 2000."),
        L("ANNEX"),
        L("Notice to travellers", x1=150),
        L("This notice sums up the rules."),
        L("Late trains", x1=120, gap=True),
        L("You may get a refund."),
    ]


def test_eurlex_structure():
    parsed = parse_law(eu_doc(), BODY, EURLEX)
    assert paths(parsed) == [
        "front", "rec1", "fn1", "rec2", "formula", "art1", "art1.a", "art1.b", "art1.c", "art1.d", "art1.e",
        "art1.f", "art1.g", "art1.h", "art1.i", "art2", "art2.1", "art2.1.a", "art2.1.a.i", "art2.1.a.ii",
        "art2.1.b", "art2.2", "signature", "annex", "annex/late-trains",
    ]
    d = by_path(parsed)
    assert d["rec1"].text == "(1) Travellers deserve clear rules for late trains, explained in plain words."
    assert d["fn1"].text == "(1) Invented Journal C 1, p. 1."
    assert d["art2"].text == "Article 2\nRefunds" and d["art2"].title == "Refunds"
    assert d["art2.1.a.i"].parent_path == "art2.1.a"
    assert d["annex"].title == "Notice to travellers"
    assert d["art2.1"].text == "1. Travellers shall be refunded:\nRefunds are paid in money."
    assert d["art2.1.b"].text.endswith("Directive 1/2000.")
    assert parsed.warnings == []


def test_line_joins_keep_real_compounds():
    d = by_path(parse_law(eu_doc(), BODY, EURLEX))
    # "Infringe-" + "ments" is a word break; "re-" + "booking" keeps its hyphen because the
    # document prints "re-booking" whole elsewhere.
    assert d["art2.2"].text == "2. Infringements are reported; re-booking is free, as re-booking always is."


def test_refs_internal_only():
    d = by_path(parse_law(eu_doc(), BODY, EURLEX))
    # "Article 1(i)" -> art1.i; "Article 9 of Directive 1/2000" is another act: not a ref.
    assert d["art2.1.b"].refs == ["art1.i"]
    assert find_refs("see Articles 1 and 2(1)", "art9", {"art1", "art2", "art2.1"}) == ["art1", "art2.1"]


def test_uk_style_points_nesting_and_inserted_paragraphs():
    col = (90.0, 505.0)
    lines = [
        L("Article 1", x0=280, x1=320, size=11.0, col=col),
        L("Definitions", x0=270, x1=330, bold=True, size=11.0, col=col),
        L("1 In this Regulation—", x0=90, size=11.0, col=col),
        L("a 'delay' means waiting,", x0=109, size=11.0, col=col),
        L("a longer text that wraps onto a line starting with the word a", x0=126, size=11.0, col=col),  # not a point
        L("b 'event' means something that—", x0=109, size=11.0, col=col),
        L("a happens—", x0=150, size=11.0, col=col),  # nested list under b
        L("i by chance, or", x0=152, size=11.0, col=col),
        L("ii by design; or", x0=149, size=11.0, col=col),
        L("b is announced.", x0=150, size=11.0, col=col),
        L("1A This paragraph was inserted later.", x0=90, size=11.0, col=col),
        L("2 A second paragraph.", x0=90, size=11.0, col=col),
        L("Textual Amendments", size=9.0, bold=True, col=col),
        L("F1 Para. 1A inserted by an invented order.", size=8.0, col=col),
        L("Article 2", x0=280, x1=320, size=11.0, col=col),
        L("Scope", x0=280, x1=320, bold=True, size=11.0, col=col),
        L("1 It applies.", x0=90, size=11.0, col=col),
    ]
    parsed = parse_law(lines, 11.0, UK_LEGISLATION)
    assert paths(parsed) == [
        "front", "art1", "art1.1", "art1.1.a", "art1.1.b", "art1.1.b.a", "art1.1.b.a.i", "art1.1.b.a.ii",
        "art1.1.b.b", "art1.1A", "art1.2", "art1-notes", "art2", "art2.1",
    ]
    d = by_path(parsed)
    assert d["art1.1.a"].text.endswith("starting with the word a")
    assert d["art1-notes"].parent_path == "art1"
    assert d["art1-notes"].text == "Textual Amendments\nF1 Para. 1A inserted by an invented order."


def test_article_jump_is_accepted_and_reported():
    lines = [L("Article 1", x0=140, x1=180), L("Text one."), L("Article 3", x0=140, x1=180), L("Text three.")]
    parsed = parse_law(lines, BODY, EURLEX)
    assert "art3" in paths(parsed)
    assert parsed.warnings == ["p1: 'Article 3' accepted although Article 2 is not printed"]


def test_cleaning_markers_and_amendment_brackets():
    lines = [
        L("▼M1"),
        L("►M1 Article 1 ◄"),
        L(f"[{MARKER_SENTINEL}1 Where a delay [{MARKER_SENTINEL}, or cancellation] occurs, see [Note]"),
        L(f"and all {MARKER_SENTINEL}... trains.]"),
    ]
    cleaned, stats = clean_lines(lines)
    assert [line.text for line in cleaned] == [
        "Article 1",
        "1 Where a delay, or cancellation occurs, see [Note]",
        "and all ... trains.",
    ]
    assert (stats.marker_lines, stats.inline_markers, stats.amendment_brackets, stats.amendment_markers) == (1, 2, 2, 3)


def test_join_text_bullets_and_notes():
    assert join_text(["Report on:", "— the first point,", "— the second."]) == "Report on:\n— the first point,\n— the second."


def test_uk_closing_clause_after_nested_list_and_omitted_paragraph():
    col, s = (90.0, 505.0), 11.0
    lines = [
        L("Article 1", x0=280, x1=320, size=s, col=col),
        L("Scope", x0=280, x1=320, bold=True, size=s, col=col),
        L("1 This Regulation applies—", x0=90, size=s, col=col),
        L("a to trains leaving a town;", x0=109, size=s, col=col),
        L("b to trains leaving elsewhere for a town that is in—", x0=109, size=s, col=col),
        L("the north of the country, or", x0=126, size=s, col=col),  # wrap: b's text position
        L("i the north if the operator is local; or", x0=156, size=s, col=col),
        L("the operator is licensed,", x0=162, size=s, col=col),  # wrap of i
        L("ii the south if the operator is foreign,", x0=153, size=s, col=col),
        L("unless the travellers were already helped.", x0=126, size=s, col=col),  # closes b's list
        L("2................................", x0=90, size=s, col=col),  # omitted paragraph
        L("3 Paragraph 1 applies only to tickets.", x0=90, size=s, col=col),
        L("Article 2", x0=280, x1=320, size=s, col=col),
        L("Delay", x0=280, x1=320, bold=True, size=s, col=col),
        L("1 Where reference is made to this Article, travellers receive—", x0=90, size=s, col=col),
        L("a 10 for short trips; or", x0=109, size=s, col=col),
        L("b 20 for long trips,", x0=109, size=s, col=col),
        L("unless the trip was free.", x0=90, size=s, col=col),  # back on the margin: the paragraph's
    ]
    parsed = parse_law(lines, s, UK_LEGISLATION)
    d = by_path(parsed)
    assert d["art1.1.b"].text.endswith("is in— the north of the country, or\nunless the travellers were already helped.")
    assert d["art1.1.b.ii"].text == "ii the south if the operator is foreign,"
    assert d["art1.2"].text == "2................................" and d["art1.2"].label == "2"
    assert d["art1.3"].parent_path == "art1"
    assert d["art2.1"].text.endswith("travellers receive—\nunless the trip was free.")
    assert d["art2.1.b"].text == "b 20 for long trips,"
    assert parsed.moves == [
        "p1: art1.1.b.ii -> art1.1.b: unless the travellers were already helped.",
        "p1: art2.1.b -> art2.1: unless the trip was free.",
    ]


def test_labels_and_citations():
    from boarding_pass.corpus.law import law_citation, law_label
    assert law_citation("art6.1.c.iii") == "Art. 6(1)(c)(iii)"
    assert law_citation("art3.1A") == "Art. 3(1A)"
    assert law_citation("art3a") == "Art. 3a"
    assert law_citation("art2.o.a.i") == "Art. 2(o)(a)(i)"
    assert law_citation("rec7") == "Recital 7"
    assert law_citation("fn1-2") == "Footnote 1 (2)"
    assert law_citation("ch3") == "Chapter III"
    assert law_citation("art7-notes") == "Art. 7, annotations"
    assert law_citation("signature-notes") == "Signature, annotations"
    assert law_citation("annex/time-limits", "Time limits") == "Annex, Time limits"
    assert law_label("art7.1.c", "", "", "(c) EUR 1 for trips.") == "(c)"
    assert law_label("art7.1.c", "", "", "c £1 for trips.") == "c"
    assert law_label("art6.1.c.iii", "", "", "iii when late.") == "iii"
    assert law_label("art7.1", "", "", "1. Where reference is made") == "1"
    assert law_label("art3.1A", "", "", "1A For the purposes") == "1A"
    assert law_label("rec7", "", "", "(7) In order to") == "(7)"
    assert law_label("art7", "Article 7", "Right to money", "Article 7\nRight to money") == "Article 7"
    assert law_label("art7-notes", "", "", "Textual Amendments") == "Annotations"
    d = by_path(parse_law(eu_doc(), BODY, EURLEX))
    assert d["art1.a"].citation == "Art. 1(a)" and d["art1.a"].label == "(a)"
