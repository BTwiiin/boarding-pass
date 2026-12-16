# Tasks, case file and rule infrastructure

The task infrastructure around the hand-written rule table. Code: `src/boarding_pass/tasks/`
(task files, case file, checks, rules machinery) and `src/boarding_pass/tools/` (tool signatures
and read tools). No rule, family solver or fact value lives here: those are in `rules/`.

## Task files

One YAML file per task: `data/tasks/<split>/<id>.yaml`, id `dev-0007` / `test-0007` / `train-0007`.
The Pydantic model is `tasks/schema.py:Task` (unknown keys are errors).

| key | meaning |
|---|---|
| `id`, `split` | `dev`, `test` or `train`; the id starts with its split |
| `family` | one of 12; `channel-redirect` and `subscription` are held out: `test` only |
| `template`, `params` | the template the task was generated from, and its parameters |
| `clock` | task time, UTC (`2026-06-01T10:15Z`) |
| `message_facts` | what the customer's message must state (values are text: a PIN keeps its leading 0) |
| `message`, `followup` | the opening message (may be empty until the wording step); `followup` is rung 3 only |
| `overlay` | rows **inserted** on top of the base world (no updates, no deletes); IDs from 900001 up per table, booking refs not in the base world |
| `case_queries` | extra read-tool calls the case file includes (validated against the read tools) |
| `gold` | `outcome` (`act`, `ask`, `redirect`, `escalate`, `inform`), `actions` (validated against the write tools), `ask_for` (note for the reviewer), `reply_must_include`, `rules` |
| `required_sections`, `distractors` | section IDs only, never document text; each requirement is a list of interchangeable IDs |

`overlay_sql()` renders the overlay as INSERTs in foreign-key order with safe literals;
`load_task_world(task)` = base world + overlay. `save_task()` writes the model's key order, so diffs
stay readable. Overlay timestamps are written as text (`2026-05-01 10:00:00`) and are UTC.

## Tools

`tools/signatures.py` has one Pydantic model per tool (`WRITE_TOOLS`, `READ_TOOLS`). Money is a
Decimal with at most 2 places (normalised to 2); currency is never an argument.

`tools/read.py:Session(con, clock)` runs the read tools on one trial's world: JSON-ready dicts,
money as `"30.00"` plus `currency`, times as `2026-06-11T06:30Z`, `{"error": "..."}` instead of an
exception, never the PIN. `get_booking`, `find_customer` and `search_bookings` need a booking
verified in the same session. The tools never import `env/law_areas.py`, directly or through
`env/seed.py` (a test checks this).

At rungs 0-2 the model answers with a **card**: `<card>{"actions": [...], "ask_for": "..."}</card>`.
`parse_card()` takes the last card in the reply and returns a `Card` or a list of readable errors.

## Case file

`tasks/casefile.py:build_case_file(task)` runs, on a fresh task world, the read calls a competent
agent would make, with the same read tools as rung 3: `get_current_date`; `verify_identity` with the
message facts (or a "not attempted" entry if any of booking ref, last name or PIN is missing); if
verified, `get_booking`, `find_customer`, and `get_flight_status` + `get_distance` for each flight on
the booking; then the task's `case_queries`. Identical calls appear once. It is built at run time,
never stored. `boarding-pass tasks show <id>` prints a task and its case file.

## Checks: `boarding-pass tasks check [--split S]`

For every task file: schema valid; file name = id; folder = split; held-out families only in `test`;
overlay IDs >= 900001 (and new booking refs / airport codes are not in the base world); the overlay
loads; every booking, ticket, passenger and flight named in a gold action exists in the task world;
required sections and distractors exist in the built corpus ("corpus not built" is a failure); no
task id twice or in two splits; no near-duplicate messages across splits (word 3-gram Jaccard >= 0.6,
empty messages skipped). One line per failure, then `Result: PASS` or `Result: FAIL` (exit 0 / 1).

## Rules and facts

- `rules/facts.yaml`: any structure; every mapping with a `value` or `amount` also has a `cite` (a
  section ID or a list of them). `load_facts()` reports the YAML path of any that do not.
- `rules/*.py`: rule functions registered with `@rule("chg-fee-by-days", cites=[...])`.
  `load_rules()` imports every file by path (once). Each static cite, and each `cite(id, *alternatives)`
  call made inside the rule body for the branch actually taken, is one requirement.
- `with trace() as tr:` around a solver call records `tr.rules` (ids in call order, once each) and
  `tr.required_sections` (requirements in order, once each); these become the task's `gold.rules`
  and `required_sections`.
- `check_cites(ids)` returns the IDs missing from `data/private/sections.parquet`.
