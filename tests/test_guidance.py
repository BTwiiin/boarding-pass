"""Guidance parser (Official Journal C-series notice): headings, lettered parts, footnotes. Invented text only."""

from boarding_pass.corpus.guidance import citation, parse_guidance
from boarding_pass.corpus.pdf_lines import Line

BODY, NOTE = 9.6, 8.5


def L(page, top, text, x0=68.0, bold=False, size=BODY):
    return Line(page=page, top=top, x0=x0, size=size, bold=bold, text=text)


LINES = [
    L(1, 40, "Official Notice"),
    L(1, 60, "Guidelines on a made-up regulation", bold=True),
    L(1, 90, "TABLE OF CONTENTS", bold=True),
    L(1, 110, "1. INTRODUCTION . . . . . . 2"),
    L(1, 125, "2. RIGHTS . . . . . . 2"),
    L(2, 90, "1. INTRODUCTION", x0=250, bold=True),
    L(2, 110, "These guidelines explain the rules (1) and do not bind"),
    L(2, 121, "anyone; see Section 2.1."),
    L(2, 150, "Article 5(3) applies (2)."),
    L(2, 300, "(1) A first note that wraps", size=NOTE),
    L(2, 310, "onto a second line.", x0=80.8, size=NOTE),
    L(2, 320, "(2) A second note.", size=NOTE),
    L(3, 90, "2. RIGHTS", x0=240, bold=True),
    L(3, 110, "2.1. Right to compensation in the event of a long", bold=True),
    L(3, 121, "delay", x0=102, bold=True),
    L(3, 140, "A. General", bold=True),
    L(3, 160, "Passengers have rights:"),
    L(3, 171, "— a first right;"),
    L(3, 182, "— a second right that is printed over two lines and is case-"),
    L(3, 193, "law based.", x0=85),
    L(3, 220, "B. Delay", bold=True),
    L(3, 240, "2.1.1. Long delay at"),
    L(3, 251, "arrival", x0=102),
    L(3, 270, "3. This line starts with a number but is not a heading (see Section B)."),
    L(3, 300, "2.1.2. Amount"),
    L(3, 320, "Three amounts apply under case-law."),  # "case-law" printed whole: the wrap above keeps its hyphen
]


def test_headings_parts_and_text():
    r = parse_guidance(LINES, BODY)
    d = {x.path: x for x in r.drafts}
    assert list(d) == ["front", "1", "fn1", "fn2", "2", "2.1", "2.1.a", "2.1.b", "2.1.1", "2.1.2"]
    assert r.warnings == [] and r.toc_lines == 3 and r.footnote_markers == 2
    assert d["front"].text == "Official Notice\nGuidelines on a made-up regulation"
    assert d["1"].text == (
        "1. INTRODUCTION\nThese guidelines explain the rules (1) and do not bind anyone; see Section 2.1.\n"
        "Article 5(3) applies (2)."
    )
    assert d["2.1"].title == "Right to compensation in the event of a long delay"  # wrapped bold heading
    assert d["2.1.a"].text == (
        "A. General\nPassengers have rights:\n— a first right;\n"
        "— a second right that is printed over two lines and is case-law based."
    )
    assert d["2.1.1"].title == "Long delay at arrival"  # wrapped level-3 heading (hanging indent)
    assert d["2.1.1"].parent_path == "2.1.b" and d["2.1.1"].level == 4
    assert d["2.1.1"].text.endswith("\n3. This line starts with a number but is not a heading (see Section B).")
    assert d["2.1.2"].parent_path == "2.1.b"
    assert d["fn1"].text == "(1) A first note that wraps onto a second line."


def test_references_and_citations():
    d = {x.path: x for x in parse_guidance(LINES, BODY).drafts}
    assert d["1"].refs == ["2.1", "fn1", "fn2"]  # "Article 5(3)" is not footnote 3
    assert citation("2.1.1") == "Section 2.1.1" and citation("2.1.b") == "Section 2.1 B"
    assert citation("fn12") == "Footnote 12" and citation("front") == "Title"
