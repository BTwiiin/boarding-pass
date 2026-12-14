# Project Scope: Airline Support Agent — from Prompts to RAG, Agents and Fine-Tuning, Measured Step by Step

## 1. Goal

Build a customer-support agent for an airline. Start with an evaluation harness, then improve the system one step at a time and measure what each step changes in quality, reliability, cost and latency.

**Headline question:**
> How close can a free local model on a laptop get to a paid frontier model on a policy-heavy customer-support task, and what does each step (prompting, RAG, agent, fine-tuning) add?

**Main result:** one chart with **cost per task** on one axis and **pass^3 (reliability)** on the other. Each system version is one point on the chart.

## 2. Domain and data

### Document corpus (English)
- **General Conditions of Carriage** of a European low-cost airline group with three operating companies (HU, UK, MT), one per company
- The airline's help-centre pages and the terms of an extra product; fees and the support-desk policy are synthetic documents invented for this project
- **EU Regulation 261/2004 (EU261)**, its UK version (**UK261**), **Regulation 2027/97** and the **Montreal Convention**, from EUR-Lex and legislation.gov.uk

Freeze the corpus at one download date and record each file's name, date and SHA-256 hash.

Hard cases to keep and label in the corpus:
- choosing which airline company's terms apply
- choosing which passenger-rights law applies (EU261, UK261 or both)
- EU261 overriding the airline's own terms
- fees and deadlines (numbers)
- near-duplicate sections

### Environment
- **DuckDB** holds invented customers, bookings, flights, payments, vouchers and claims.
- Each trial gets a **fresh in-memory DuckDB** loaded from seed files (Parquet or SQL), so trials can run in parallel and repeat exactly.
- **Grading compares the database's final state** with the expected state (SQL `EXCEPT` in both directions), plus checks on the reply text where needed.

### Tools (~15–18)
`find_customer`, `verify_identity`, `get_booking`, `search_bookings`, `get_flight_status`, `search_flights`, `change_flight`, `cancel_booking`, `add_baggage`, `correct_passenger_name`, `request_refund`, `issue_wallet_credit`, `file_compensation_claim(regime: eu261 | uk261)`, `escalate_to_human`, `search_policy` (the retrieval tool), `get_current_date`, `calculate`.

- Tools that change the database are what the grader checks.
- Include deliberate traps:
  - overlapping pairs (refund vs. wallet credit)
  - actions blocked by policy (cancellation and change deadlines)
  - `verify_identity` required before any write
- One or two tools fail at random, to test how the agent recovers from errors.

### Task sets (no overlap, ever)
| Set | Size | Use |
|---|---|---|
| Dev | ~30 | Iterating on prompts and settings, and choosing models |
| Test | ~120 | Reported results only. Never used to tune anything |
| Train | ~300 | Teacher runs for fine-tuning only |

- Generate tasks with a cheap model from templates that cover the hard cases above.
- Tag each task with the document sections needed to solve it, so retrieval can be scored separately.

## 3. Model selection

Models are not fixed yet. They're chosen in two stages, the way they would be in a production project.

### Stage 1: shortlist from public benchmarks and hard constraints
| Role | Public benchmarks to check | Hard constraints |
|---|---|---|
| Main agent and teacher | τ²-bench (tool-using agents following a policy, the closest match to this task), BFCL (function calling), IFEval (instruction following) | Open weights; fits the target machine's memory with room for the context; licence allows publishing results |
| Fine-tuning student | Same as above | ~8B or smaller; supported by MLX LoRA; licence allows publishing adapters |
| Embedding model | MTEB (English retrieval tasks) | Small and fast enough to run locally |
| Reranker | MTEB reranking / BEIR | Small and fast enough to run locally |
| Task and data generation | — | Free tier or very low cost |
| Paid ceiling | τ²-bench, BFCL | One full run over the test set fits the project's API budget |

Treat leaderboard scores with caution: they're often reported by the vendors themselves and may be contaminated. The shortlist only decides which models get tested.

### Stage 2: bake-off on the project's own dev set
- 2–3 candidates per role
- **Agent models:** measure task success, valid tool calls, generation and prompt-reading speed (tokens/s) on the target machine, and peak memory.
- **Embedding models and rerankers:** measure recall@k and MRR on the tagged dev tasks.
- Record the results and the reasons for each choice in `docs/model_selection.md`.

## 4. Stack

- **Python** with an **OpenAI-compatible client**, so switching between local and API models is a config change.
- Local runtime: **Ollama / LM Studio / mlx-lm server**, decided by the bake-off (speed and tool-calling support).
- **Agent loop written by hand in plain Python.** No agent framework.
- **DuckDB** for the environment and for analysing results.
- Retrieval: **BM25 + embeddings + hybrid with a reranker**.
- **Pydantic** for tool definitions.
- **MLX LoRA** for fine-tuning.
- Every model call is logged (prompt, response, tokens, latency, cost) to JSONL or Parquet.

## 5. Evaluation

- **Main metrics:**
  - task success rate
  - **pass^3**: all 3 repeated runs succeed
  - tokens per task
  - p50/p95 latency
  - € per task. For local runs, report €0 plus wall-clock time.
- **Retrieval metrics:** recall@k and MRR against each task's tagged sections.
- **Agent metrics:** wrong tool calls, calls that break policy, steps per task.
- **Statistics:** at least 3 runs per configuration, confidence intervals, and a stated minimum difference that counts as real.
- **LLM judge:** only for reply quality, if used at all. It must be calibrated against ~50 labels written by hand (Cohen's kappa) before it's trusted.
- **Error analysis:** group failures into categories (retrieval miss, wrong document, policy violation, wrong tool, wrong arguments, gave up, made something up).
- **Checks done by hand:**
  - every test task
  - the grader's verdict on 10–15 tasks
  - a sample of retrieval results

## 6. Experiment ladder

| # | Configuration | Question |
|---|---|---|
| 0 | Closed book (no documents) | How much does the model already know? |
| 1 | Naive prompt → structured prompt with few-shot examples | What does prompting alone add? |
| 2 | RAG: BM25 → embeddings → hybrid + reranker; chunking variants | What does retrieval add, and which kind? |
| 3 | Agent: tools plus retrieval the agent calls itself | What do tools and multi-step reasoning add? Reliability (pass^3)? |
| 4 | Paid API model with the best setup | Where is the ceiling? |
| A | **Document vs. memory:** change 10–20 rules in a copy of the corpus | Does the agent follow the retrieved document or what it remembers? |
| B | **Fine-tuning:** LoRA on the student model, using the teacher's successful runs on Train tasks only | Before vs. after, vs. teacher, vs. ceiling. Quality per GB and per second |

Experiment B comes last. If it's cut, it moves to "future work" and the project is still complete.

## 7. Deliverables

- GitHub repo with one command to reproduce the evaluation
- README containing:
  - the cost-vs-reliability chart
  - a results table for each step
  - error-analysis findings
  - limitations
- A write-up: blog post or a longer report

## 8. Out of scope (future work)

- Porting the agent to LangGraph ("same agent, two implementations")
- Tool-sprawl study (15 → 80+ tools, tool retrieval)
- Second domain in Polish (telecom terms)
- Model routing and cascades
- Prompt-injection and guardrail testing beyond basic checks

## 9. Open decisions to settle at the start

1. Model shortlist and bake-off (section 3)
2. Local runtime: Ollama vs. LM Studio vs. mlx-lm server
3. Chunking strategy and chunk-metadata schema (airline company, section, effective date)
4. Task template format and how tasks are generated and checked
5. Whether to use an LLM judge for reply quality, or grade only on database state plus rule-based text checks
6. Repo structure and config format for switching between experiments
