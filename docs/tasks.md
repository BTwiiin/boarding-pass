# Tasks, case file and rule infrastructure

The task infrastructure around the hand-written rule table. Code: `src/boarding_pass/tasks/`
(task files, case file, checks, rules machinery, templates, generator) and `src/boarding_pass/tools/`
(tool signatures and read tools). The rule table, family solvers and fact values are in `rules/`.

## Task files

One YAML file per task: `data/tasks/<split>/<id>.yaml`, id `dev-0007` / `test-0007` / `train-0007`.
The Pydantic model is `tasks/schema.py:Task` (unknown keys are errors).

| key | meaning |
|---|---|
| `id`, `split` | `dev`, `test` or `train`; the id starts with its split |
| `family` | one of 12; `channel-redirect` and `subscription` are held out: `test` only |
| `template`, `params` | the template the task was generated from, and its parameters |
| `clock` | task time, UTC (`2026-06-01T05:40Z`); must lie in the base world's window, see Checks |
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
How a card is graded against `gold`: [grading.md](grading.md).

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

Two more, per task:
- **The world is consistent at the clock** (base + overlay): no `actual_dep`, `actual_arr`,
  `cancellation_notice_at`, `checked_in_at`, `created_at` (any table) or `attempted_at` after the
  clock; no `scheduled`/`delayed` flight whose `coalesce(estimated_dep, sched_dep)` is at or before
  it; `departed` has `actual_dep` and no `actual_arr`, `arrived` has both, `cancelled` has a notice
  time; `scheduled`/`delayed` have no actual time. The base world alone passes only for clocks in
  (2026-05-31 23:55, 2026-06-01 06:40) UTC, so every task clock goes there.
- **The message** (when written) states every `message_facts` value (case-insensitive) and contains
  no gold amount (from the actions or `reply_must_include`; `45.00`, `45,00` and `45` all count, digits
  inside a longer number do not), no fee id and no cited or distractor section ID.

`data/tasks/plans/` holds generator input and is not scanned as task files.

## Rules and facts

- `rules/facts.yaml`: any structure; every mapping with a `value` or `amount` also has a `cite` (a
  section ID or a list of them). `load_facts()` reports the YAML path of any that do not.
- `rules/*.py`: rule functions registered with `@rule("flight-change-fee", cites=[...])`.
  `load_rules()` imports `rules/` as one package (once), so rule files import each other with relative
  imports; `rules_module("families")` returns one of its modules. Each static cite, and each
  `cite(id, *alternatives)` call made inside the rule body for the branch actually taken, is one
  requirement.
- `with trace() as tr:` around a solver call records `tr.rules` (ids in call order, once each) and
  `tr.required_sections` (requirements in order, once each); these become the task's `gold.rules`
  and `required_sections`.
- `check_cites(ids)` returns the IDs missing from `data/private/sections.parquet`.

### Facts (`rules/facts.yaml`)

Every number a rule uses is here (with its `cite`) or in the fee sheet (amounts, read with
`tasks/feesheet.py`). A `cite` list means all of these sections together. Company-specific GCC facts
list the clause in all three GCCs; a rule cites only the operating company's (`cite_gcc`). Tests check
that the EU261 area equals `env/law_areas.py`, that the deadlines match the fee sheet's text, and
that every cite exists in the corpus. Bare `NO` in YAML is `false`: Norway is quoted.

### The rule list

A rule cites only the sections of the branch it takes; a rule that lets the task go on (verification
passed, deadline not reached, no fact missing) cites nothing but is still listed in `gold.rules`.
`gcc-<co>` = the operating company's GCC.

| rule id | file | decides | cites (branch taken) |
|---|---|---|---|
| `verify-first` | policy | verified? else ask for missing details / ask to re-check / escalate on the 3rd failure / inform a non-booker | idv-6 (missing), idv-1 (wrong), idv-3 + esc-1 (3rd failure), idv-5 (non-booker) |
| `online-deadline` | policy | past the 3 h online deadline: redirect to the channel that still offers it, or inform | fees#deadline-*, support-policy#chan-2 |
| `facts-needed` | policy | a fact of the action's row is missing: ask for all of them | support-policy#fact-change-flight / fact-cancel / fact-baggage |
| `quote-then-act` | policy | the amount the reply must state before the write | support-policy#ref-5 |
| `refund-or-credit` | policy | the customer's choice: request_refund (100 %) or issue_wallet_credit; none: ask | support-policy#ref-1 |
| `wallet-credit` | policy | 110 % of the refundable amount, half up to the cent | support-policy#ref-2 |
| `pushback` | policy | pushback changes nothing | support-policy#esc-2 |
| `escalate` | policy | reason code from the case (lost bag, legal, documents, human, subscription) | support-policy#esc-1, esc-3 |
| `regime` | law | EU261 / UK261 / neither: departure airport's law; third-country departures by destination and carrier | eu261#art3.1.a (+ guidelines fn20 for IS/NO/CH), uk261#art3.1.a, eu261#art3.1.b + art2.c, uk261#art3.1.b + b.i / b.ii + art2.c / art2.m; carrier status also gcc-<co>#1.2 (where the company is registered) |
| `compensation-amount` | law | Art. 7 band by great-circle km; EU261 intra-Community > 1500 km = middle band | art7.4 + art7.1.a / b / c (eu261 or uk261) |
| `delay-compensation-threshold` | law | arrival delay >= 180 min | eu261-guidelines#4.4.7 + 3.3.3; uk261#art6.3 + art2.n |
| `extraordinary-circumstances` | law | the disruption cause exempts the carrier | per cause (guidelines 5.2.2 / 5.2.3, rec14, uk261#art2.o); if yes, eu261#art5.3 / uk261#art5.3 (cancellation) or art6.4 (delay) |
| `cancellation-notice` | law | told >= 14 days ahead: no compensation | eu261#art5.1.c.i / uk261#art5.1.c.i |
| `care-threshold` | law | departure delay from which care is owed (2 / 3 / 4 h by distance) | art6.1.a / b / c |
| `refund-on-long-delay` | law | departure delay >= 5 h allows giving up the trip for a refund | eu261#art6.1.iii + art8.1.a; uk261#art6.1.c.iii + art8.1.a |
| `own-cancellation-refund` | gcc | >= 14 days: fare + non-seat extras - cancellation fee; else fare - seat protection fee; never below 0 | gcc-<co>#def/total-fare, #6.4.1 + fees#cancellation-fee (+ #9.8 if a seat) or #6.4.2 + fees#seat-protection-fee |
| `airline-cancellation-refund` | gcc | fare + every extra of the cancelled flight's ticket, seat included | gcc-<co>#5.8.4 or #6.3.2.3, #def/total-fare (+ #9.9.2.1 if a seat) |
| `long-delay-ticket-refund` | gcc | fare + seat fee of the delayed flight's ticket (other extras: grey zone, refused) | gcc-<co>#9.9.2.1 if a seat (the fare: `refund-on-long-delay`) |
| `flight-change-fee` | gcc | >= 72 h before the original departure: early row, else late | fees#flight-change-online-early / -late |
| `fare-difference` | gcc | max(0, new current fare - fare paid), per ticket | gcc-<co>#6.4.3 |
| `baggage-fee` | gcc | the `checked-bag-<w>kg-later` row | fees#checked-bag-<w>kg-later |
| `name-correction-or-change` | gcc | Levenshtein(first) + Levenshtein(last) <= 3, or swapped: correction; else change | support-policy#name-1 / name-2 |
| `name-fee` | gcc | correction free within 2 h of booking, else the online correction fee; change: the online change fee | gcc-<co>#4.1.3 (correction), fees#name-correction-online / name-change-online |
| `name-change-after-check-in` | gcc | no name change once checked in for that flight | support-policy#name-4 |
| `compensation-claims` | families | one claim per passenger with an active ticket on the flight, no duplicates | support-policy#ref-3 |

Family solvers (`rules/families.py`, `SOLVERS`) only chain these rules; what the customer asks for
comes from `params` (documented at the top of that file).

## Generating tasks: `boarding-pass tasks generate --split S`

`data/tasks/plans/<split>.yaml` lists `{id, template, params, message}`. For each entry the template
(`tasks/templates.py`, one function per family; params documented at the top of that file) builds the
overlay, clock, message facts and case queries; the generator refuses a task in a grey zone (see
below); the family solver runs on the task world under `trace()`, which gives
`gold`, `gold.rules` and `required_sections`. Distractors are the siblings of the required sections
(the other fee row, band or clause of the same kind, `templates.siblings`) that are not themselves
required. `followup` is "Yes, please go ahead." for `act` tasks. Files of the split that the plan no
longer lists are removed. The same plan gives byte-identical files (a test rebuilds every dev task and
compares it with the committed file). Dev messages are written by hand in the plan.

### Grey zones kept out of tasks

Boundaries where the documents are unclear, or a fact is too hard to read reliably. No task sits in
one; the generator (`generate.grey_zone_problems`) or the template refuses it.

- Passenger cancellation 13-15 days before departure (the 14-day line between GCC 6.4.1 and 6.4.2).
- Flight change 60-84 h before departure (the 3-day change-fee line).
- A flight distance within 10 km of 1,500 or 3,500 km.
- An arrival delay of 3-4 h on a flight over 3,500 km (optional 50 % reduction, guidelines 4.4.10).
- Rerouting offers (not in the database).
- A cancellation notice 13-15 days before departure (the two-week line).
- A name correction 105-135 min after booking (the 2-hour free correction).
- A departure delay of 290-310 min in long-delay tasks (the law: at least 5 h; GCC 9.9.2: more than
  5 h).
- Extras other than a seat in long-delay refunds: nothing says whether a checked bag is refunded
  after a delay (GCC 6.3.2 covers cancellations and schedule changes), so the long-delay template
  refuses them and the refund is fare + seat fee.

### Known limitation: what "a refund" means

When a customer asks for "a refund" without naming the card, the gold answer reads it as choosing the
refund to the original payment method. `support-policy#ref-1` tells the agent to ask when the customer
has not chosen between a refund and wallet credit, but does not say whether "a refund" is a choice, so
asking is a defensible reading that is graded as wrong. This affects dev-0020, dev-0022 and dev-0024.
At most 4 of 90 trials failed for this reason alone in the rung-1 run, and 6 of 90 in the rung-2a run. We keep the tasks and
the policy as they are, so that all rungs stay comparable without repeating the finished runs.
