# Retrieval (rung 2b)

`boarding-pass retrieval build` cuts the corpus into chunks with both strategies and writes them to
`data/private/chunks/` (git-ignored). `boarding-pass retrieval search "<query>" [--chunks fixed|structure]
[-k 5]` searches them with BM25. The support policy and the fee sheet are not in the index: they are
always in the prompt.

## Sections and chunks

A **section** is one numbered unit of a document (`eu261#art7.1.b`), made by the corpus build. Gold labels
name sections. A **chunk** is what search returns. Each chunk records its `spans`: which part of which
section it contains.

| | A. fixed | B. structure |
|---|---|---|
| boundaries | every 350 tokens, 50 overlap | one numbered rule with its sub-points |
| too long | n/a | over 400 tokens with the header: split at sub-points, repeating the rule's introduction; without sub-points at line breaks, then sentences, then a fixed size |
| too short | n/a | under 40 tokens: merged with the next rule under the same heading (the last one with the rule before it) |
| chunks | 477 | 1,263 |
| median tokens, header included | 381 | 110 |

Both start with the same kind of header line, `[document · headings · citation]`, so only the boundaries
differ. Tokens are counted with the agent model's tokenizer.

Fixed windows cut 129 sections that would fit in one chunk and hold none of them whole. One is a gold
section on dev (`eu261-guidelines#4.4.7`), so strategy A cannot reach full recall. In strategy B every
section that fits is whole in at least one chunk.

## Hit rule

A chunk is a hit for a required section if it contains the whole section. If the section is too long for
one chunk, a chunk that comes mostly from it counts. Three gold sections on dev are too long
(`eu261-guidelines#3.3.3`, `#5.2.2`, `#5.2.3`); for those the deciding paragraph may be in another
part, so their score is slightly optimistic. The rule was fixed before any retrieval was scored.

## BM25

Written in plain Python (`retrieval/bm25.py`), with the usual defaults k1 = 1.5 and b = 0.75, not tuned.
Words are compared exactly: no stemming, no stop-word list.

## Evaluation

`boarding-pass retrieval eval [--split dev] [--details]` scores the search alone, without the agent model.
The query is the customer's message. Only tasks that need a document outside the prompt count (19 of the 30
dev tasks, 71 requirements), and every number is a mean over tasks.

- **recall@k:** the share of a task's requirements met by the first k chunks.
- **recall@2000tok, recall@4000tok:** the same for the chunks that fit into a token budget. Fixed chunks are
  about 3.5 times as long as structure chunks, so recall@k alone would favour them.
- **MRR:** 1 / rank of the first chunk that meets any requirement.

**Company filter:** of the three companies' conditions of carriage, only the ones of the booking's own
company are searched. The company is on the tickets in the case file, which the agent sees too. If there
is no booking in the case file, nothing is filtered. Laws are never filtered: a flight of company hu that
departs from the UK can fall under UK261.

## Embeddings

`uv run --group embeddings boarding-pass retrieval eval --search qwen3-0.6b` (or `gemma-300m`). The models run
with sentence-transformers from the local Hugging Face cache, at a fixed revision. Queries and chunks get the
prompts published in each model's own configuration, not tuned on dev. The chunk vectors are saved in
`data/private/index/` and rebuilt when the model revision or any chunk text changes.

## Query rewriter

`boarding-pass retrieval rewrite` (needs the local model server): the agent's model reads the customer's
message and the case file and writes 3 to 6 search queries (`prompts/rewriter.md`; thinking off,
temperature 0). They are saved once per split under a hash of the prompt and the model settings, so every
search method gets the same queries. The prompt was fixed before scoring. `retrieval eval --rewritten`
compares the message alone with message + queries.

**Merging.** The message and every query are searched separately. The lists are merged by turns: the best
chunk of each list, then each second best, without duplicates. Our first attempt added up points
(reciprocal rank fusion, k = 60). It favoured chunks that were mid-list for many queries over the best hit
of a single one: in the 10 dev tasks that need the law, the Commission guidelines took 85 of the 100
top-10 places. The queries ask different questions, so each one now gets its own places.

Dev, company filter, structure chunks (recall@10 / recall@20 / recall in 4,000 tokens):

| search | message | + queries, points | + queries, turns |
|---|---|---|---|
| BM25 | 0.336 / 0.357 / 0.336 | 0.358 / 0.426 / 0.384 | 0.442 / 0.545 / 0.552 |
| Qwen3-Embedding-0.6B | 0.359 / 0.448 / 0.413 | 0.414 / 0.472 / 0.472 | 0.469 / 0.554 / 0.547 |

Merging by turns was chosen after seeing the dev scores of the first attempt, so its dev score is slightly
optimistic.

## Hybrid

`--search hybrid-qwen3-0.6b`: each query is searched with BM25 and with the embedding model, and the two
lists are merged by reciprocal rank fusion (k = 60, equal weight). With rewritten queries, the merged lists
then take turns. Dev, company filter, message + queries, turns:

| search | chunks | recall@10 | recall@20 | recall in 4,000 tokens | MRR |
|---|---|---|---|---|---|
| BM25 | structure | 0.442 | 0.545 | 0.552 | 0.435 |
| Qwen3-Embedding-0.6B | structure | 0.469 | 0.554 | 0.547 | 0.380 |
| hybrid | structure | 0.474 | 0.575 | 0.511 | 0.399 |
| BM25 | fixed | 0.480 | 0.568 | 0.480 | 0.473 |
| Qwen3-Embedding-0.6B | fixed | 0.310 | 0.517 | 0.301 | 0.257 |
| hybrid | fixed | 0.537 | 0.570 | 0.537 | 0.494 |

On structure chunks the hybrid does not clearly beat either search alone: recall@10 +0.032 [-0.06, 0.13]
against BM25 and +0.005 [-0.03, 0.03] against Qwen (paired bootstrap over 19 tasks).

## Defined terms

`retrieval/terms.py`: the conditions of carriage and the subscription terms define their terms and write
them with capitals ("Total Fare"). When a retrieved chunk uses one, the chunk with its definition is put
right behind it. All defined terms are treated alike, the definition comes from the same document, and terms
inside a definition are not followed. Structure chunks only: fixed windows cut definitions apart.

@k now means the k best chunks plus the definitions they bring; `tokens@k` is the mean cost. `all@k` is the
share of tasks with every required section found. Dev, 19 tasks, company filter, message + queries, turns:

| search | terms | recall@10 | recall@20 | recall in 4,000 tokens | all@10 | all@20 | tokens@10 |
|---|---|---|---|---|---|---|---|
| BM25 | no | 0.442 | 0.545 | 0.552 | 5/19 | 6/19 | 2,344 |
| BM25 | yes | 0.539 | 0.650 | 0.605 | 5/19 | 7/19 | 3,057 |
| Qwen3-Embedding-0.6B | no | 0.469 | 0.554 | 0.547 | 5/19 | 5/19 | 1,995 |
| Qwen3-Embedding-0.6B | yes | 0.579 | 0.664 | 0.651 | 8/19 | 9/19 | 2,655 |
| hybrid | no | 0.474 | 0.575 | 0.511 | 5/19 | 5/19 | 2,378 |
| hybrid | yes | 0.584 | 0.706 | 0.603 | 8/19 | 9/19 | 3,124 |

Recall in 4,000 tokens, which counts the definitions' cost, rises for all three: BM25 +0.053 [0.01, 0.10],
Qwen +0.103 [0.03, 0.19], hybrid +0.092 [0.03, 0.17]. No search method clearly beats another. With Qwen,
the 9 tasks that need no law article are complete at 20 chunks; none of the 10 that need one is. The step
was added after seeing which sections were missing on dev, so its dev score is slightly optimistic.

## Reranker

`retrieval eval --search qwen3-0.6b --rewritten --rerank bge-v2-m3` (or `qwen3-reranker-0.6b`): the reranker
reads each query together with its 50 best chunks and sorts them again; then the queries take turns and the
definitions are added. Depth and prompts (each model's own) were fixed before scoring. Both models reproduce
reference scores: BGE those of its model card, Qwen those of the card's reference code. Dev, 19 tasks,
structure chunks, company filter, message + queries, turns, terms:

| setup | recall@10 | recall@20 | recall in 4,000 tokens | all@10 | all@20 | MRR |
|---|---|---|---|---|---|---|
| Qwen3-Embedding-0.6B, no reranker | 0.579 | 0.664 | 0.651 | 8/19 | 9/19 | 0.364 |
| + bge-reranker-v2-m3 | 0.634 | 0.737 | 0.693 | 8/19 | 9/19 | 0.476 |
| + Qwen3-Reranker-0.6B | 0.572 | 0.665 | 0.595 | 8/19 | 8/19 | 0.413 |

BGE is ahead of no reranker, but not clearly: recall@10 +0.055 [-0.06, 0.16], recall@20 +0.073 [-0.01, 0.16].
It gains only on the 10 tasks that need a law article (recall@20 0.361 -> 0.499), and completes no more tasks.
The Qwen reranker shows no gain. Scoring all tasks took about 3.4 minutes with BGE and 7 with Qwen, roughly
10 and 22 seconds per task.

## Rung 2b: the agent run

Setup chosen on dev: structure chunks, company filter, rewritten queries, Qwen3-Embedding-0.6B, turns,
defined terms, top 20 chunks, no reranker. `boarding-pass retrieval fetch` saves each task's sections in
`data/private/retrieved/`; the experiment config names that file (`retrieved`). All trials of a task see the
same queries and sections, so pass^3 leaves out the variation of the rewriter.

`prompts/rung2b.md` is the rung-2a prompt with the found sections (`{{retrieved}}`) in place of the full
documents. Its introduction also says that the search can miss a section or bring an irrelevant one, and,
as in rung 1a, that the model may use what it knows for anything the documents do not cover.

### Result (dev, 30 tasks x 3 trials, thinking on)

| | rung 1a, no documents | rung 2a, whole corpus | rung 2b, retrieval |
|---|---|---|---|
| success rate | 0.689 [0.533, 0.833] | 0.656 [0.511, 0.789] | 0.711 [0.556, 0.856] |
| pass^3 | 0.600 | 0.467 | 0.633 [0.467, 0.800] |
| prompt tokens per trial | about 8k | about 149k | 12.8k |
| latency p50 | 43 s | 107 s | 54 s |

Paired differences of rung 2b: against 1a +0.022 [-0.06, 0.10] success and +0.033 [-0.10, 0.17] pass^3;
against 2a +0.056 [-0.02, 0.13] and +0.167 [0.00, 0.33]. None is clear of noise. Retrieval does as well as
the whole corpus with about a twelfth of the prompt tokens and half the latency, but neither shows a gain
over no documents.

Correct trials by what a task needs (1a / 2a / 2b): no document 33 / 29 / 32 of 33; conditions of carriage
only 14 / 16 / 18 of 27; a law article 15 / 14 / 14 of 30.

The 26 failures, sorted by hand (one reader, small counts):

| cause | trials | tasks |
|---|---|---|
| a section that decides the case was not found | 5 | dev-0016 (3), dev-0021 (2) |
| the deciding text was in the prompt, but misused | 15 | refund amounts dev-0005/0006/0008 (8), dev-0015 (3), choice of law dev-0022 (2), name rules dev-0012/0014 (2) |
| asked instead of acting ("refund" read as an open choice) | 6 | dev-0020 (3), dev-0024 (2), dev-0022 (1) |

In dev-0016 the policy rule on the choice of law was also in the prompt, so better search might not fix it.
A missing required section does not decide the outcome by itself: all 10 law tasks missed at least one, and
14 of their 30 trials were still correct.
