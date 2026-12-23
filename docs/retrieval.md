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
