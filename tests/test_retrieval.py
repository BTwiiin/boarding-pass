"""Chunking and BM25 on small invented documents; one token = one word, so sizes are easy to count."""

import re

import pytest

from boarding_pass.retrieval.bm25 import BM25Index
from boarding_pass.retrieval.chunks import (Chunk, Section, Span, fixed_chunks, read_chunks, structure_chunks,
                                            write_chunks)


def word_spans(text):
    return [m.span() for m in re.finditer(r"\S+", text)]


def section(path, text, parent=None, title="", label=""):
    return Section(f"doc#{path}", "doc", "hu", f"doc#{parent}" if parent else None, label, path, title, text)


def ids(chunk):
    return [s.section_id.split("#")[1] for s in chunk.spans]


def words(n, word="w"):
    return " ".join(f"{word}{i}" for i in range(n))


RULE = [
    section("7", "7 Compensation", title="Compensation", label="7"),
    section("7.1", "Passengers shall receive:", parent="7"),
    section("7.1.a", "(a) 250 for short flights;", parent="7.1"),
    section("7.1.b", "(b) 400 for longer flights.", parent="7.1"),
]


def test_rule_keeps_its_sub_points_and_its_heading_goes_into_the_header():
    (chunk,) = structure_chunks(RULE, word_spans)
    assert ids(chunk) == ["7.1", "7.1.a", "7.1.b"] and all(s.whole and s.section_fits for s in chunk.spans)
    assert chunk.header == "[doc · 7 Compensation · 7.1]"
    assert chunk.text.startswith(chunk.header + "\nPassengers shall receive:\n(a) 250")


def test_long_rule_is_split_at_sub_points_and_repeats_the_introduction():
    rule = [section("1", "You may choose:"), *(section(f"1.{i}", words(12, f"p{i}x"), parent="1") for i in range(4))]
    chunks = structure_chunks(rule, word_spans, max_tokens=32, min_tokens=5)
    assert [ids(c) for c in chunks] == [["1", "1.0", "1.1"], ["1", "1.2", "1.3"]]
    assert all(c.n_tokens <= 32 and "You may choose:" in c.body for c in chunks)


def test_long_section_without_sub_points_is_split_at_sentences():
    text = " ".join(f"{words(9, f's{i}x')}." for i in range(5))
    chunks = structure_chunks([section("1", text)], word_spans, max_tokens=25, min_tokens=5)
    assert len(chunks) == 3 and all(c.n_tokens <= 25 for c in chunks)
    assert not any(s.section_fits or s.whole for c in chunks for s in c.spans)
    assert " ".join(c.body for c in chunks) == text


def test_section_without_any_break_is_split_at_a_fixed_size():
    chunks = structure_chunks([section("1", words(100))], word_spans, max_tokens=30, min_tokens=5)
    assert all(c.n_tokens <= 30 for c in chunks) and " ".join(c.body for c in chunks) == words(100)


def test_small_rules_are_merged_only_under_the_same_heading():
    doc = [section("1", "1 One", title="One", label="1"), section("1.1", words(3), parent="1"),
           section("1.2", words(20), parent="1"), section("1.3", words(20), parent="1"),
           section("1.4", words(3), parent="1"),
           section("2", "2 Two", title="Two", label="2"), section("2.1", words(3), parent="2")]
    chunks = structure_chunks(doc, word_spans, max_tokens=60, min_tokens=10)
    assert [ids(c) for c in chunks] == [["1.1", "1.2"], ["1.3", "1.4"], ["2.1"]]


def test_fixed_windows_overlap_and_record_cut_sections():
    doc = [section("1", words(6, "a")), section("2", words(6, "b"))]
    chunks = fixed_chunks(doc, word_spans, size=8, overlap=2)
    assert [ids(c) for c in chunks] == [["1", "2"], ["2"]]
    first, cut = chunks[0].spans
    assert first.whole and not cut.whole and cut.section_fits
    assert chunks[0].body.split() == [*words(6, "a").split(), "b0", "b1"]
    assert chunks[1].spans[0].whole and chunks[1].body == words(6, "b")


def test_chunks_survive_the_file(tmp_path):
    chunks = structure_chunks(RULE, word_spans)
    write_chunks(chunks, tmp_path / "structure.jsonl")
    assert read_chunks("structure", tmp_path) == chunks
    with pytest.raises(FileNotFoundError, match="retrieval build"):
        read_chunks("fixed", tmp_path)


def chunk(name, body, company="hu"):
    return Chunk(name, "doc", company, "[doc]", body, len(body.split()), [Span(f"doc#{name}", 0, 1, 1, True)])


def test_bm25_ranks_rare_words_and_filters():
    index = BM25Index([chunk("a", "the bag the flight the seat"), chunk("b", "the refund of the bag"),
                       chunk("c", "the flight"), chunk("d", "the refund", "uk")])
    assert [c.chunk_id for c, _ in index.search("Refund, bag!", k=2)] == ["b", "d"]
    assert [c.chunk_id for c, _ in index.search("refund", keep=lambda c: c.company == "uk")] == ["d"]
    assert index.search("compensation") == []


def test_bm25_score_by_hand():
    """Two chunks of 2 words each (header included), so the length factor is 1 and tf = 1:
    score = idf = ln(1 + (2 - 1 + 0.5) / (1 + 0.5)) = ln 2."""
    ((best, score),) = BM25Index([chunk("a", "refund"), chunk("b", "seat")]).search("refund")
    assert best.chunk_id == "a" and score == pytest.approx(0.693147, abs=1e-6)


class FakeModel:
    """Embeds a text as its counts of two words, scaled to length 1."""
    calls = 0

    def encode_document(self, texts, **_):
        type(self).calls += 1
        rows = [[t.count("bag") + 1e-6, t.count("seat")] for t in texts]
        return [[x / (a * a + b * b) ** 0.5 for x in (a, b)] for a, b in rows]

    encode_query = encode_document


def test_embedding_index_ranks_filters_and_reuses_the_saved_vectors(tmp_path):
    pytest.importorskip("numpy")
    from boarding_pass.retrieval.embeddings import EmbeddingIndex, Embedder

    chunks, embedder = [chunk("a", "bag bag"), chunk("b", "seat"), chunk("c", "bag seat", "uk")], Embedder("m", "r", "1")
    index = EmbeddingIndex(embedder, chunks, FakeModel(), tmp_path)
    assert index.build_seconds is not None
    assert [c.chunk_id for c, _ in index.search("seat", k=2)] == ["b", "c"]
    assert [c.chunk_id for c, _ in index.search("seat", keep=lambda c: c.company == "uk")] == ["c"]
    assert EmbeddingIndex(embedder, chunks, FakeModel(), tmp_path).build_seconds is None  # same: read from disk
    changed = [*chunks[:2], chunk("c", "seat seat", "uk")]
    assert EmbeddingIndex(embedder, changed, FakeModel(), tmp_path).build_seconds is not None


def test_embedding_index_rejects_nan(tmp_path):
    np = pytest.importorskip("numpy")
    from boarding_pass.retrieval.embeddings import EmbeddingIndex, Embedder

    class Broken:
        def encode_document(self, texts, **_):
            return np.full((len(texts), 2), np.nan)

    with pytest.raises(ValueError, match="NaN"):
        EmbeddingIndex(Embedder("m", "r", "1"), [chunk("a", "bag")], Broken(), tmp_path)


# --- rewriter and merging ---------------------------------------------------------------------------------

def test_parse_queries():
    from boarding_pass.retrieval.rewrite import RewriteError, parse_queries

    assert parse_queries('```json\n["refund  after delay", "seat fee"]\n```') == ["refund after delay", "seat fee"]
    for bad in ("no list", "[]", '["a", 3]', '["a", ""]', '["a"'):
        with pytest.raises(RewriteError):
            parse_queries(bad)


def test_fuse_adds_the_points_of_every_list():
    from boarding_pass.retrieval.rewrite import fuse

    a, b, c = chunk("a", "x"), chunk("b", "x"), chunk("c", "x")
    fused = fuse([[a, b], [c, b]], k=10)
    assert [x.chunk_id for x, _ in fused] == ["b", "a", "c"]  # b is second twice: 2/62 > 1/61
    assert fused[0][1] == pytest.approx(2 / 62) and fused[1][1] == pytest.approx(1 / 61)
    assert len(fuse([[a, b], [c, b]], k=1)) == 1


def test_queries_are_saved_and_checked_against_the_message(tmp_path, monkeypatch):
    from boarding_pass.llm.client import CallRecord
    from boarding_pass.retrieval import rewrite
    from boarding_pass.tasks.store import load_tasks

    monkeypatch.setattr(rewrite, "load_identity", dict)
    monkeypatch.setattr(rewrite, "render_messages", lambda prompt, task, identity: [{"role": "user", "content": task.id}])
    tasks, path = load_tasks("dev")[:2], tmp_path / "q" / "dev.json"

    def reply(answer, **kw):
        return lambda messages: CallRecord(request={}, answer=answer, started_at="", ended_at="", latency_s=1.0, **kw)

    with pytest.raises(rewrite.RewriteError, match="dev-0001"):
        rewrite.generate(tasks, reply("sorry"), path)
    with pytest.raises(rewrite.RewriteError, match="HTTP 500"):
        rewrite.generate(tasks, reply(None, infra_error="HTTP 500"), path)
    assert not path.exists()
    rewrite.generate(tasks, reply('["one", "two"]'), path)
    assert rewrite.read_queries(path, tasks) == {t.id: ["one", "two"] for t in tasks}
    changed = [tasks[0].model_copy(update={"message": "other"}), tasks[1]]
    with pytest.raises(rewrite.RewriteError, match="dev-0001"):
        rewrite.read_queries(path, changed)


def test_take_turns_gives_every_list_its_places():
    from boarding_pass.retrieval.rewrite import take_turns

    a, b, c, d = (chunk(x, "x") for x in "abcd")
    assert [x.chunk_id for x in take_turns([[a, b], [c, b, d]], k=10)] == ["a", "c", "b", "d"]
    assert [x.chunk_id for x in take_turns([[a, b], [a, c]], k=2)] == ["a", "b"]
    assert take_turns([], k=5) == []


def test_hybrid_merges_by_rank_and_passes_the_filter_on():
    from boarding_pass.retrieval.hybrid import HybridIndex

    a, b, c = chunk("a", "x"), chunk("b", "x"), chunk("c", "x", "uk")

    class Fixed:
        def __init__(self, *ranked):
            self.ranked = ranked

        def search(self, query, k=10, keep=None):  # scores on any scale: they are ignored
            return [(x, 1000.0 - i) for i, x in enumerate(self.ranked) if keep is None or keep(x)][:k]

    index = HybridIndex([Fixed(a, b), Fixed(c, b)])
    assert [x.chunk_id for x, _ in index.search("q")] == ["b", "a", "c"]  # b is in both lists
    assert [x.chunk_id for x, _ in index.search("q", keep=lambda x: x.company == "hu")] == ["b", "a"]
    assert len(index.search("q", k=1)) == 1


def test_defined_terms_bring_their_definitions():
    from boarding_pass.retrieval.terms import DefinedTerms, term_names

    assert term_names("DAY(S)") == ["DAY"] and term_names("GOVERNMENT DECREE/DECREE") == ["GOVERNMENT DECREE", "DECREE"]
    names = {"total-fare": "TOTAL FARE", "fare": "FARE", "place": "PLACE OF DEPARTURE"}
    sections = {"doc": [Section(f"doc#def/{slug}", "doc", "hu", None, "", "", title, title)
                        for slug, title in names.items()]}
    total, fare, place = (chunk(f"def/{slug}", "Fare" + title) for slug, title in names.items())
    terms = DefinedTerms(sections, [total, fare, place])

    def used(body):
        return [c.chunk_id for c in terms.used_in(chunk("a", body))]

    assert used("We refund the Total Fare.") == ["def/total-fare"]  # not also "Fare"
    assert used("Fares from the Place of Departure") == ["def/fare", "def/place"]
    assert used("the total fare, Farewell") == []
    assert terms.used_in(total) == []  # one step only
    other = Chunk("x", "other", "hu", "[x]", "Total Fare", 2, [])
    assert terms.used_in(other) == []  # the definition of another document does not count
    a, b = chunk("a", "Total Fare"), chunk("b", "Total Fare and Fare")
    assert [c.chunk_id for c in terms.follow([a, b, total])] == ["a", "def/total-fare", "b", "def/fare"]


def test_reranker_sorts_only_the_top_and_saves_its_scores(tmp_path):
    from boarding_pass.retrieval.rerank import Reranker, RerankedIndex

    chunks = [chunk(n, n * size) for n, size in (("a", 1), ("b", 3), ("c", 2), ("d", 9))]

    class First:
        def search(self, query, k=10, keep=None):
            return [(c, 0.0) for c in chunks if keep is None or keep(c)][:k]

    class ByLength:
        calls = 0

        def predict(self, pairs, **_):
            self.calls += len(pairs)
            return [len(text) for _, text in pairs]

    model, reranker = ByLength(), Reranker("m", "r", "1")
    index = RerankedIndex(First(), reranker, model, tmp_path, depth=3)
    assert [c.chunk_id for c, _ in index.search("q")] == ["b", "c", "a", "d"]  # d is behind the depth
    assert [c.chunk_id for c, _ in index.search("q", k=1)] == ["b"]
    assert model.calls == 3
    RerankedIndex(First(), reranker, model, tmp_path, depth=3).search("q")
    assert model.calls == 3  # read from disk
    index.search("another query")
    assert model.calls == 6

    class Broken:
        def predict(self, pairs, **_):
            return [float("nan")] * len(pairs)

    with pytest.raises(ValueError, match="NaN"):
        RerankedIndex(First(), reranker, Broken(), tmp_path / "x").search("q")


def test_fetched_sections_are_saved_for_the_prompt(tmp_path):
    from boarding_pass.retrieval.context import RetrievedError, fetch, read_retrieved, save
    from boarding_pass.tasks.store import load_tasks

    tasks = load_tasks("dev")[:2]
    chunks = [chunk(n, f"text {n}") for n in "abc"]
    extra = chunk("def", "a definition")
    found = fetch(lambda q, k, keep: chunks if q == "one" else chunks[::-1], tasks, {t.id: ["one"] for t in tasks},
                  lambda top: [top[0], extra, *top[1:]], k=2)
    assert [c.chunk_id for c in found[tasks[0].id]] == ["c", "def", "a"]  # message first, then query "one"
    path = save(found, tasks, {"k": 2}, "dev", tmp_path)
    assert read_retrieved(path, tasks)[tasks[0].id] == "[doc]\ntext c\n\n[doc]\na definition\n\n[doc]\ntext a"
    with pytest.raises(RetrievedError, match="dev-0001"):
        read_retrieved(path, [tasks[0].model_copy(update={"message": "other"})])
    with pytest.raises(RetrievedError, match="not found"):
        read_retrieved(tmp_path / "none.json", tasks)
