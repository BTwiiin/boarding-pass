"""GCC parser tests. All text is invented; no airline document text appears here."""

from collections import Counter

from boarding_pass.corpus.gcc import is_valid_next, join_lines, parse_gcc
from boarding_pass.corpus.pdf_lines import Line, remove_furniture
from boarding_pass.corpus.sections import assemble

BODY, HEAD = 11.0, 14.0


def lines(*specs):
    """specs: (text,) for body lines, (text, size) otherwise; one page per 1000 chars is irrelevant."""
    return [Line(page=1, top=100.0 + i, x0=40.0, size=s[1] if len(s) > 1 else BODY, bold=False, text=s[0])
            for i, s in enumerate(specs)]


def by_path(parsed):
    return {d.path: d for d in parsed.drafts}


def test_valid_next_numbers():
    assert is_valid_next(None, (1,))
    assert not is_valid_next(None, (2,))
    assert is_valid_next((6, 4), (6, 4, 1))  # first child
    assert is_valid_next((6, 4, 3), (6, 4, 4))  # next sibling
    assert is_valid_next((6, 4, 3), (6, 5))  # parent's sibling
    assert is_valid_next((6, 4, 3), (7,))
    assert not is_valid_next((6, 4), (6, 6))  # skipped number
    assert not is_valid_next((6, 4), (3, 1))  # backwards (e.g. a reference at line start)


def test_clauses_titles_and_text():
    parsed = parse_gcc(lines(
        ("Invented Conditions", HEAD),
        ("1. Opening", HEAD),
        ("1.1. The traveller must bring a valid", ),
        ("ticket to the gate.",),
        ("1.2. Snacks",),  # short, title-like body-size line: a title
        ("1.2.1. Snacks are sold on board;",),
        ("2. Second Part Heading That", HEAD),
        ("Wraps", HEAD),
        ("2.1. See 1.1 and 1.2.1 for details.",),
    ), BODY)
    d = by_path(parsed)
    assert list(d) == ["front", "1", "1.1", "1.2", "1.2.1", "2", "2.1"]
    assert d["front"].text == "Invented Conditions"
    assert d["1.1"].text == "1.1. The traveller must bring a valid ticket to the gate."
    assert d["1.2"].title == "Snacks" and parsed.shape_titles == ["1.2"]
    assert d["2"].title == "Second Part Heading That Wraps"
    assert d["1.2.1"].parent_path == "1.2" and d["1.2.1"].level == 3
    assert d["2.1"].refs == ["1.1", "1.2.1"]
    assert parsed.warnings == []


def test_wrapped_short_line_is_not_a_title():
    parsed = parse_gcc(lines(
        ("1. Opening", HEAD),
        ("1.1. Claims and complaints (including the",),
        ("small print) are handled by post.",),
    ), BODY)
    assert by_path(parsed)["1.1"].title == ""


def test_out_of_sequence_number_is_kept_as_text_and_reported():
    parsed = parse_gcc(lines(
        ("1. Opening", HEAD),
        ("1.1. Fees for extra services are listed, with their deadlines, in clause",),
        ("4.2. of the price list.",),  # a wrapped reference, not a clause
    ), BODY)
    d = by_path(parsed)
    assert "4.2" not in d
    assert d["1.1"].text.endswith("clause 4.2. of the price list.")
    assert len(parsed.warnings) == 1 and "'4.2'" in parsed.warnings[0]


def test_skipped_first_child_is_accepted_with_a_note():
    parsed = parse_gcc(lines(
        ("1. Opening", HEAD),
        ("1.1. the first item, printed without its own sub-number;",),
        ("1.1.2. the second item;",),
    ), BODY)
    assert "1.1.2" in by_path(parsed)
    assert "skips 1.1.1" in parsed.warnings[0]


def test_definitions_become_their_own_sections():
    parsed = parse_gcc(lines(
        ("1. Opening", HEAD),
        ("1.1. Words below have special meanings.",),
        ("2. Meaning of words /", HEAD),
        ("Definitions", HEAD),
        ("BOARDING CARD: the paper you show at the gate,",),
        ("printed or on a phone.",),
        ("DAY(S): calendar days.",),
        ("3. Booking", HEAD),
    ), BODY)
    d = by_path(parsed)
    assert d["def/boarding-card"].text == "BOARDING CARD: the paper you show at the gate, printed or on a phone."
    assert d["def/boarding-card"].title == "BOARDING CARD"
    assert d["def/boarding-card"].parent_path == "2"
    assert "def/day-s" in d
    assert d["3"].text == "3. Booking"


def test_annex_restarts_numbering_in_its_own_namespace():
    parsed = parse_gcc(lines(
        ("1. Opening", HEAD),
        ("1.1. Some text.",),
        ("Annex", HEAD),
        ("(to the invented conditions)", HEAD),
        ("This annex lists limits.",),
        ("1. Delay",),
        ("Limits apply per traveller.",),
    ), BODY)
    d = by_path(parsed)
    assert d["annex"].title == "Annex (to the invented conditions)"
    assert d["annex.1"].parent_path == "annex" and d["annex.1"].level == 2
    assert d["annex.1"].title == "Delay"


def test_join_lines():
    assert join_lines(["a well-", "known rule"]) == "a well-known rule"
    assert join_lines(["Some", "Thing-", "Else"]) == "Some Thing- Else"
    assert join_lines(["items:", "• one", "• two"]) == "items:\n• one\n• two"
    assert join_lines(["hyphen­", "ated"]) == "hyphenated"


def test_page_numbers_and_running_footers_are_removed():
    raw = []
    for page in (1, 2, 3):
        raw.append((Line(page, 780.0, 300.0, 8.0, False, str(page)), 800.0))  # page number
        raw.append((Line(page, 5.0, 40.0, 8.0, False, f"Invented Ltd - page {page} of 3"), 800.0))
        raw.append((Line(page, 400.0, 40.0, BODY, False, "Body text"), 800.0))
    kept, removed = remove_furniture(raw, n_pages=3)
    assert [line.text for line in kept] == ["Body text"] * 3
    assert removed == Counter({"#": 3, "Invented Ltd - page # of #": 3})


def test_assemble_offsets_point_into_document_text():
    parsed = parse_gcc(lines(("1. Opening", HEAD), ("1.1. Text one.",), ("1.2. Text two.",)), BODY)
    doc_text, sections = assemble("inv", "hu", "gcc", parsed.drafts)
    for s in sections:
        assert doc_text[s.char_start:s.char_end] == s.text
    assert [s.section_id for s in sections][:3] == ["inv#front", "inv#1", "inv#1.1"]
    assert sections[2].parent_id == "inv#1"


def placed(*specs):
    """specs: (text, x0): body-size lines at a given left edge."""
    return [Line(page=1, top=100.0 + i, x0=x0, size=BODY, bold=False, text=text) for i, (text, x0) in enumerate(specs)]


def test_closing_clause_after_sub_items_goes_to_the_parent():
    # Clause numbers at x=40, clause text column at x=90; sub-items at x=60, wrapping at x=130.
    parsed = parse_gcc(placed(
        ("1. Rules", 40),
        ("1.1. A traveller may bring the following", 40),
        ("items on board:", 90),
        ("1.1.1. one small bag with a handle and a", 60),
        ("zip;", 130),
        ("OR", 90),  # a connector between items stays with the item
        ("1.1.2. one umbrella,", 60),
        ("Items not listed here are refused at", 90),  # closing clause: back on the text column
        ("the gate.", 90),
        ("1.2. Travellers who arrive late may", 40),
        ("be refused, and rebooking costs extra.", 90),  # a wrap of an ordinary clause: stays
    ), BODY)
    d = by_path(parsed)
    assert d["1.1"].text == "1.1. A traveller may bring the following items on board:\nItems not listed here are refused at the gate."
    assert d["1.1.1"].text == "1.1.1. one small bag with a handle and a zip; OR"
    assert d["1.1.2"].text == "1.1.2. one umbrella,"
    assert d["1.2"].text == "1.2. Travellers who arrive late may be refused, and rebooking costs extra."
    assert parsed.moves == ["p1: 1.1.2 -> 1.1: Items not listed here are refused at"]


def test_gcc_citations():
    from boarding_pass.corpus.gcc import gcc_citation
    assert gcc_citation("17.2.2") == "17.2.2"
    assert gcc_citation("annex.4") == "Annex 4"
    assert gcc_citation("def/applicable-law", "APPLICABLE LAW") == "Definition: APPLICABLE LAW"
    assert gcc_citation("front") == "Front matter"


def test_move_closing_clause_correction():
    import pytest
    from boarding_pass.corpus.sections import SectionDraft, move_closing_clause
    drafts = [
        SectionDraft(path="2", parent_path=None, level=1, label="2", title="", text="2. Refunds are:", pages=[1]),
        SectionDraft(path="2.a", parent_path="2", level=2, label="a", title="", text="a half, or", pages=[1]),
        SectionDraft(path="2.b", parent_path="2", level=2, label="b", title="", text="b all, paid in money.", pages=[2]),
    ]
    note = move_closing_clause(drafts, "2.b", "paid in money")
    assert drafts[2].text == "b all,"
    assert drafts[0].text == "2. Refunds are:\npaid in money." and drafts[0].pages == [1, 2]
    assert note == "2.b -> 2: paid in money"
    with pytest.raises(ValueError):
        move_closing_clause(drafts, "2.a", "not there")
