"""The hit rule and the retrieval metrics on hand-made chunks, and the company filter."""

import pytest

from boarding_pass.retrieval.chunks import Chunk, Span
from boarding_pass.retrieval.evaluate import booking_companies, company_filter, searchable
from boarding_pass.retrieval.metrics import is_hit, recall_at_k, recall_at_tokens, reciprocal_rank
from boarding_pass.tasks.store import load_tasks


def chunk(*spans):
    return Chunk("c", "doc", "hu", "[doc]", "x" * sum(s.chars for s in spans), 0, list(spans))


A = Span("doc#a", 0, 100, 100, True)  # whole
B = Span("doc#b", 0, 50, 50, True)  # whole
C_CUT = Span("doc#c", 0, 90, 100, True)  # would fit in a chunk, but is cut here
LONG_MOST = Span("doc#long", 500, 900, 3000, False)  # 400 characters of a section too long for one chunk
LONG_LITTLE = Span("doc#long", 0, 30, 3000, False)


def test_whole_section_is_a_hit():
    assert is_hit(chunk(A, B), "doc#a") and is_hit(chunk(A, B), "doc#b")


def test_missing_or_cut_section_is_not_a_hit():
    assert not is_hit(chunk(A), "doc#b")
    assert not is_hit(chunk(C_CUT), "doc#c")


def test_long_section_needs_most_of_the_chunk():
    assert is_hit(chunk(LONG_MOST, A), "doc#long")
    assert not is_hit(chunk(LONG_LITTLE, A), "doc#long")


def test_recall_counts_requirements_in_the_first_k():
    ranked = [chunk(B), chunk(C_CUT), chunk(A)]
    required = [["doc#a"], ["doc#b"]]
    assert recall_at_k(ranked, required, 1) == 0.5
    assert recall_at_k(ranked, required, 3) == 1.0


def test_one_of_the_alternatives_is_enough():
    assert recall_at_k([chunk(A)], [["doc#x", "doc#a"]], 5) == 1.0
    assert recall_at_k([chunk(A, B)], [["doc#a", "doc#b"]], 5) == 1.0  # one requirement, not two


def test_nothing_found():
    assert recall_at_k([], [["doc#a"]], 5) == 0.0


def test_task_without_requirements_is_an_error():
    with pytest.raises(ValueError, match="without requirements"):
        recall_at_k([chunk(A)], [], 5)


def test_recall_within_a_token_budget():
    big, small = chunk(A), chunk(B)
    big.n_tokens, small.n_tokens = 300, 100
    required = [["doc#a"], ["doc#b"]]
    assert recall_at_tokens([big, small], required, 400) == 1.0
    assert recall_at_tokens([big, small], required, 399) == 0.5
    assert recall_at_tokens([big, small], required, 299) == 0.0


def test_reciprocal_rank_is_the_first_hit_of_any_requirement():
    assert reciprocal_rank([chunk(C_CUT), chunk(B), chunk(A)], [["doc#a"], ["doc#b"]]) == 0.5
    assert reciprocal_rank([chunk(C_CUT)], [["doc#a"]]) == 0.0


def conditions(company):
    return Chunk("c", f"gcc-{company}", company, "", "", 0)


def test_company_filter_drops_other_conditions_but_never_a_law():
    keep = company_filter({"hu"})
    assert keep(conditions("hu")) and not keep(conditions("uk")) and not keep(conditions("mt"))
    assert keep(Chunk("c", "uk261", "uk", "", "", 0)) and keep(Chunk("c", "gcc-page", "all", "", "", 0))
    assert all(company_filter(set())(conditions(c)) for c in ("hu", "uk", "mt"))


def test_filter_keeps_every_required_section_on_dev():
    tasks = {t.id: t for t in load_tasks("dev")}
    assert booking_companies(tasks["dev-0022"]) == {"hu"}  # and it needs UK261
    assert booking_companies(tasks["dev-0025"]) == set()  # verification failed: no booking in the case file
    for task in tasks.values():
        keep = company_filter(booking_companies(task))
        for doc_id in {s.split("#")[0] for r in searchable(task) for s in r}:
            assert keep(Chunk("c", doc_id, doc_id.removeprefix("gcc-"), "", "", 0)), (task.id, doc_id)
