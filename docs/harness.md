# Evaluation harness (rungs 0-2)

At rungs 0-2 the model gets one request per trial: a system and a user message built from a prompt
template. It answers with a reply that ends in a resolution card. The harness builds the prompts,
calls an OpenAI-compatible server `trials` times per task, grades each reply with `grade_reply`
([grading.md](grading.md)), writes everything to a run directory and prints a report. There are no
tool calls and no agent loop here: those come at rung 3. The client (`llm/client.py`), the run
directory and logs (`harness/run.py`) and the metrics and report (`analysis/`) are separate, so rung 3
can reuse them.

## Configs (`src/boarding_pass/config.py`)

Plain YAML validated by Pydantic; unknown keys are errors.

`configs/models/<name>.yaml`:

| key | meaning |
|---|---|
| `name` | the model file's name |
| `base_url` | the server, e.g. `http://127.0.0.1:8080/v1` (mlx-lm) or `http://127.0.0.1:11434/v1` (Ollama) |
| `model` | the model id sent to the server |
| `api_key_env` | optional: the name of an environment variable holding the key; local servers need none |
| `sampling` | `temperature`, `top_p`, `top_k`, `min_p`, `presence_penalty`, `repetition_penalty`, each optional. `temperature`, `top_p` and `presence_penalty` are sent as normal arguments; the others go in `extra_body` |
| `max_tokens` | the reply's token limit |
| `extra_body` | a free mapping sent as-is, e.g. `chat_template_kwargs: {enable_thinking: false}`. A key set both here and in `sampling` is an error |
| `request_timeout_s` | per request (default 600) |
| `stream_usage` | ask for token usage in the stream (default true); turn off for a server that rejects `stream_options` |
| `price_eur_per_mtok` | `input` and `output`, EUR per million tokens; 0 for local models |

`configs/experiments/<name>.yaml`:

| key | meaning |
|---|---|
| `name`, `rung` | the experiment's name and rung |
| `model` | the NAME of a file in `configs/models/` |
| `prompt` | a template path under `prompts/` |
| `split`, `task_ids` | the split, and optionally a subset of its task ids |
| `limit` | only the first N tasks (set by `--limit N`) |
| `trials` | trials per task (default 3) |
| `concurrency` | requests at a time (default 1; more for paid APIs) |
| `bootstrap_seed` | the seed of the bootstrap intervals (default 0) |

The **resolved config** is the experiment with its `model` name replaced by the model file's content.
`--set key=value` overrides apply to it, with dotted keys (`--set model.sampling.temperature=0.7
--set trials=1`). Values are read as YAML: `0.7` is a number, `null` is empty, `{a: 1}` a mapping. The
resolved config is saved in the run directory, and the overrides are saved in `meta.json`. An
experiment given as a path (`.../experiments/x.yaml`) takes its model file from the sibling
`.../models/` folder.

Examples: `configs/models/local-mlx.yaml`, `configs/models/local-ollama.yaml` (fill in `model` and the
model maker's recommended sampling) and `configs/experiments/rung0-dev.yaml`.

## Templates and slots (`src/boarding_pass/harness/prompt.py`)

A template file has a `===system===` part and a `===user===` part (`prompts/rung0.md`). Slots:

| slot | filled with |
|---|---|
| `{{case_file}}` | `render_case_file(task)`: the read-tool results a competent agent would have looked up |
| `{{message}}` | the customer's message |
| `{{write_tools}}` | the 8 write tools, generated from the Pydantic models in `tools/signatures.py`: name, docstring if any, each argument with its type, allowed values and limits. Never hand-written, so the prompt cannot drift from the grader |
| `{{doc:<doc_id>}}` | the document's sections from `data/private/sections.parquet` in reading order (`ord`). A section whose text starts with its title line is a heading: the title becomes a Markdown heading (level 0 = `##`, level 1 = `###`, ...), nested under the template's own `#` heading, and the rest of its text follows. Other sections are their text as it is. Nothing is rewritten, summarised or dropped |

An unknown slot or document is an error. Slots are filled in one pass: text a slot inserts is never
read as a slot.

**At rungs 0-1 the fee sheet and the support policy are always in the prompt** (`{{doc:fees}}`,
`{{doc:support-policy}}`). So every `fees#...` and `support-policy#...` section in a task's
`required_sections` is always in context. Only the GCC and law sections have to come from the model's
memory (rungs 0-1) or from retrieval (rung 2).

## Identity

The committed prompts, documents and tasks never name the airline; they use placeholders:
`{AIRLINE}`, `{COMPANY_HU}`, `{COMPANY_UK}`, `{COMPANY_MT}`, `{CARRIER_HU}`, `{CARRIER_UK}`,
`{CARRIER_MT}`. The harness replaces them in the final messages with the values from the git-ignored
`data/private/identity.yaml`. This covers the case file, where flight numbers look like
`{CARRIER_HU}9101`, and the customer message. It uses plain string replacement, never `str.format`,
because the case file is JSON full of braces.

- A missing file or key fails the run before any model call, and before the run directory is made.
- Any `{UPPER_CASE}` placeholder left after replacement fails the run.
- Error messages name keys, never values.
- The rendered messages must not contain the synthetic documents' notice. The check reuses the corpus
  build's list (`corpus.markdown_docs.forbidden_phrases`):
  - the notice sentences are checked in the whole prompt;
  - the words that say a document is invented are checked only in the synthetic documents' text, as
    in the build.

The real names therefore appear only in `calls.jsonl` (the prompts as sent) and on screen with
`prompt show`.

## Client (`src/boarding_pass/llm/client.py`)

The `openai` package, with streaming chat completions. Each call records:

- the request: messages and every parameter sent;
- the full text and the reasoning. Reasoning comes from a `reasoning_content` / `reasoning` delta
  field, or from a leading `<think>...</think>` block. Text before a `</think>` with no opening tag
  also counts as reasoning, for chat templates that put `<think>` into the prompt;
- `finish_reason`;
- prompt, completion and reasoning tokens, from the stream's usage, which is requested with
  `stream_options.include_usage`. They are null if the server sends none, and never estimated;
- time to first token: the first streamed reasoning or content token;
- total latency, and start and end timestamps.

The grader sees only the **answer**: the content with the reasoning block removed.

**Infra errors:** a connection error, timeout or HTTP 5xx is retried 3 times, after 2, 4 and 8 s.
After that, or on any other HTTP error (4xx), the trial is recorded as an infra error with the
message. An infra error is not a model failure. A reply cut off at `max_tokens`
(`finish_reason == "length"`) is a normal graded trial; the report counts these.

## Run directory (`src/boarding_pass/harness/run.py`)

`runs/<YYYY-MM-DD>-<experiment>-<config hash>/`. The hash is 8 hex digits of the sha256 of the resolved
config. `runs/` is git-ignored.

| file | content |
|---|---|
| `config.resolved.yaml` | the resolved config |
| `meta.json` | git commit + dirty flag; sha256 of `data/corpus_manifest.csv`, `data/private/sections.parquet` and the prompt template; the server's `/models` answer; Python, openai and duckdb versions; start and end time; one entry per session (start, end, overrides). Never identity values |
| `calls.jsonl` | one line per trial's call (section above), with task id and trial. Holds the real names |
| `trials.jsonl` | one row per finished trial, appended as it finishes: a crash loses only the trials still in flight |
| `trials.parquet` | the same rows as a table, rewritten after each trial; a resumed trial replaces its infra-error row |
| `report.md` | the report |

`trials.parquet` columns:
- `task_id`, `family`, `outcome`, `trial`;
- every `Grade` field, with lists as lists, all null for an infra-error trial;
- `prompt_tokens`, `completion_tokens`, `reasoning_tokens`, `ttft_s`, `latency_s`, `finish_reason`;
- `attempts`, `infra_error` (null or the message), `started_at`, `ended_at`.

**Trial order:**
- Trials run task by task in task-id order, and the trials of one task run one after another.
- With `concurrency > 1`, that many requests run at once and are written as they finish.
- Every prompt is rendered before the first call, so a template or identity problem stops the run at
  once.

`--resume <run_dir>` skips the (task, trial) pairs that already have a graded result. That is, only
infra errors and trials that never ran are run again. It refuses if the resolved config or the prompt
template differs from the run's. Without `--resume`, an existing run directory is an error.

## Metrics (`src/boarding_pass/analysis/metrics.py`)

Infra-error trials are left out of every metric; the rest are "graded" trials. If any infra errors are
left, the report says so in its first line and lists them at the end.

- **success rate** = correct trials / graded trials.
- **pass^k**, for k = 1..n: per task with n graded trials and c correct, pass^k = C(c,k) / C(n,k),
  averaged over tasks. This is the τ-bench estimator. With n = 3 for every task, pass^1 = success
  rate, and pass^3 = the share of tasks with all 3 correct. A task with fewer than k graded trials is
  left out of pass^k, and the report says how many were.
- **card valid** = valid cards / graded trials.
- **Tokens and time:**
  - mean prompt, completion and reasoning tokens per trial (over trials with counts);
  - p50 and p95 of latency and of time to first token (linear interpolation);
  - the run's wall-clock time (the sum of its sessions);
  - EUR per task: (prompt tokens × input price + completion tokens × output price) / 1e6, summed per
    task and averaged over tasks; 0 for local models;
  - the count of `finish_reason == "length"`.
- **95% confidence intervals**, for success rate, pass^3 and card valid: a percentile bootstrap over
  TASKS. The tasks are resampled with replacement, each keeping all its trials; 10,000 resamples; seed
  `bootstrap_seed`.
- **Per family:** counts only, no intervals: correct trials, the sum of per-task pass^3 (with 3 trials,
  the number of tasks with all 3 correct) over tasks with at least 3 graded trials, and valid cards.
- **Format warnings:** the count of each code.
- **Comparing two runs:** a paired bootstrap over the tasks both runs share. The same resampled tasks
  are used for both runs, with the same count and seed. It gives the difference (this run minus the
  other) in success rate and in pass^3, its 95% interval, and whether the interval excludes 0.

## CLI

```
uv run boarding-pass prompt show <experiment> <task_id> [--set k=v ...]
uv run boarding-pass run <experiment> [--set k=v ...] [--resume <run_dir>] [--limit N]
uv run boarding-pass report <run_dir> [--compare <other_run_dir>]
```

- `prompt show` prints exactly what the model sees for one task. It needs `identity.yaml`, like a
  real run.
- `run` prints one line per trial (task, trial, correct yes / NO / INFRA, seconds, tokens), then the
  report, which it also writes to `report.md`.
- `report` prints a run's report; with `--compare` it adds the paired comparison.
- `<experiment>` is a name in `configs/experiments/` or a path to a `.yaml` file.

## Serving the full-corpus prompt (rung 2a)

`mlx_lm.server --model mlx-community/Qwen3.6-35B-A3B-4bit --port 8080 --prompt-cache-size 2 --prefill-step-size 256`

The rung-2a prompt is ~149k tokens. With the default settings the GPU ran out of memory after reading
~104k of them. Two settings keep it within memory:

- `--prefill-step-size 256`: the server reads the prompt in chunks, and the temporary memory for one
  chunk grows with chunk size x tokens already read. Measured at 32k tokens: 6.9 GB with chunks of
  2,048 (the default), 1.7 GB with 512. Scaled up to 149k tokens that is ~32 GB and ~8 GB, so ~4 GB
  with 256. Reading is slightly slower (4 % between 2,048 and 512 at 32k tokens).
- `--prompt-cache-size 2`: each stored prompt cache takes ~3 GB and the server keeps up to 10 by
  default. Two are enough: the shared system message (all the documents, read once) and the current
  task's prompt. The server drops the system message's cache last.
