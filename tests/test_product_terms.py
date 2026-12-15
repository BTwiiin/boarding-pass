"""Product-terms helpers: table rows as sections, and names kept out of IDs. Invented text only."""

from boarding_pass.corpus.build import _insert_table
from boarding_pass.corpus.id_terms import IdTerm, denied, rename_definitions
from boarding_pass.corpus.sections import SectionDraft
from boarding_pass.corpus.tables import Table, TableRow


def draft(path, parent=None, level=1, title="", text="", citation=""):
    return SectionDraft(path=path, parent_path=parent, level=level, label="", title=title, text=text,
                        pages=[1], citation=citation or path)


def test_table_rows_become_child_sections_of_the_anchor():
    drafts = [draft("4", text="4. LIMITS"), draft("4.1", "4", 2, text="4.1. No trips on these dates:"),
              draft("4.1.1", "4.1", 3, text="4.1.1. see below."), draft("4.2", "4", 2, text="4.2. Other.")]
    table = Table(
        header=["From a town *\nto anywhere", "Dates"],
        rows=[TableRow(["Northland;\n(Point 3.1)", "on 1 May;\nfrom 2 to 3 June."], [5]),
              TableRow(["South Isles;", "on 9 May."], [5, 6])],
        boxes=[],
    )
    out = _insert_table(drafts, "4.1", table)
    assert [d.path for d in out] == ["4", "4.1", "4.1.1", "4.1/northland", "4.1/south-isles", "4.2"]
    d = {x.path: x for x in out}
    assert d["4.1"].text == "4.1. No trips on these dates:\nFrom a town * to anywhere | Dates"
    assert d["4.1/northland"].text == "Northland; (Point 3.1)\non 1 May;\nfrom 2 to 3 June."
    assert d["4.1/northland"].citation == "4.1, Northland" and d["4.1/northland"].parent_path == "4.1"
    assert d["4.1/south-isles"].pages == [5, 6] and d["4.1/south-isles"].level == 3


def test_listed_names_are_kept_out_of_ids_and_citations():
    terms = [IdTerm("Acme Air", "the-airline"), IdTerm("SkyPass", "")]
    drafts = [draft("2", text="2. DEFINITIONS"),
              draft("def/acme-air", "2", 2, title="Acme Air", citation="Definition: Acme Air"),
              draft("def/month", "2", 2, title="Month", citation="Definition: Month")]
    notes = rename_definitions(drafts, terms)
    assert [d.path for d in drafts] == ["2", "def/the-airline", "def/month"]
    assert drafts[1].citation == "Definition: the airline" and notes == ["a listed definition term -> def/the-airline"]
    ids = ["doc#def/the-airline", "doc#3.1", "doc#def/sky-pass-rules"]  # the last one must fail the build
    assert denied(ids + ["Definition: Acme-Air"], terms) == ["doc#def/sky-pass-rules", "Definition: Acme-Air"]
