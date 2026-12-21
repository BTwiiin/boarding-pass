# Grading

The grader compares one trial with the task's stored `gold` (see [tasks.md](tasks.md)) and says yes or
no: **resolution correct**. It never runs the rule table and never imports `rules/` or
`env/law_areas.py`; the gold was computed once, when the task was generated. Code:
`src/boarding_pass/grading/`.

The same grader serves every rung. At rungs 0-2 the actions come from the resolution card at the end
of the reply (`grade_reply`); at rung 3 they will come from the executed tool calls
(`grade_actions(task, actions, reply_text, ask_for)`, the core both entry points share).

## The definition

```
resolution_correct = card_valid AND actions_match AND text_ok AND ask_for_ok
```

1. **card_valid**: `parse_card` (in `tools/signatures.py`) reads the last `<card>...</card>` block
   and returns a `Card`. It is lenient on purpose: a ```` ```json ```` fence inside the card, an
   upper-case tag and a missing `actions` or `ask_for` key are all accepted. `read_card`
   (`grading/card.py`) returns the same result plus **format warnings** for each leniency used
   (`fence`, `tag_case`, `missing_actions`, `missing_ask_for`, and `multiple_cards` when there is more
   than one card). Warnings never make a card invalid; they are counted, so we can see how often a
   model needs the leniency. An invalid card makes the trial wrong; the text check still runs, for
   the diagnostics. At rung 3 there is no card, so `card_valid` is always true there.
2. **actions_match**: the model's actions and the gold actions are equal as multisets, after both
   go through the same canonicalisation (below).
3. **text_ok**: every item of `gold.reply_must_include` appears in the reply with all card blocks
   removed. Amounts compare as numbers; other items as case-insensitive substrings.
4. **ask_for_ok**: on an `ask` task the card's `ask_for` is not empty (after removing spaces). Other
   outcomes have no ask_for condition. Its content is never compared: what the model asks for is
   free text, which we read ourselves.

`inform` tasks (dev-0014, dev-0017, dev-0023) have no actions and nothing in `reply_must_include`,
so an empty card passes them. This is the settled choice for now; revisit it with the LLM-judge
decision.

## Canonical actions (`grading/canonical.py`)

Several different lists of tool calls do the same thing. Each rule below makes such lists compare
equal; the dev task that needs it is named.

| rule | why | needed by |
|---|---|---|
| order is ignored | the order of writes in a card does not change the result | dev-0019 (cancel, refund, claim in any order) |
| per-ticket tools are split into one item per ticket (`change_flight`, `add_baggage`, `cancel_booking`, `correct_passenger_name`); every other argument is kept | one call for four tickets does the same as two calls for two; fees and fare differences are already per ticket | dev-0010 (gold: two `add_baggage` calls, one per passenger pair, = one call for four tickets), dev-0012 (two corrections of one ticket = one of two), dev-0003, dev-0005, dev-0020 (one call for two tickets = one per ticket) |
| a ticket listed twice gives two items | doing it twice is a different result: it shows up as an extra action | |
| `request_refund` and `issue_wallet_credit` are summed per (tool, booking ref) | two refunds adding up to the gold amount pay the customer the same; a refund never matches a wallet credit (they are different results, support-policy ref-1) | dev-0005 (a refund per passenger), dev-0006 / dev-0021 (wallet credit, not refund) |
| `reason` (refund, wallet credit), `summary` (escalation) and the escalation's optional `booking_ref` are dropped | free text cannot be compared exactly; the escalation's booking ref is optional in the tool | dev-0024 (refund reason), dev-0026 to dev-0028 (escalation summary) |
| `booking_ref`: spaces removed at both ends, upper case | models copy the reference as the customer typed it | every act task |
| `new_first` / `new_last`: Unicode NFC, spaces at both ends removed, inner spaces collapsed, case folded; diacritics stay | "Szabó" can be one code point or "o" + an accent: they must match; but "Lukasz" for "Łukasz" is a wrong name | dev-0013 (Szabó), dev-0012 |
| money: Decimal, exact to the cent | a wrong rounding is a wrong amount: 90.18 is not 90.19 | dev-0006 (110 % of 81.99 = 90.189, half up = 90.19) |
| everything else exact: `fee_id` (incl. null), `regime`, `reason_code`, `kind`, `weight_kg`, IDs | each is a graded decision | dev-0002 (late fee row), dev-0016 (uk261), dev-0013 (free correction: `fee_id` null) |

## The number rule (`grading/text.py`)

The text check first removes every `<card>...</card>` block (any letter case), so an amount that is
only in the card does not count as quoted to the customer. Then:

- A number is a maximal run of digits joined by single separators: `.`, `,`, a space, a no-break
  space or a narrow no-break space, with a digit on both sides. Currency signs, codes and letters
  around it are ignored: `€85`, `85€`, `85 EUR`, `EUR 85.00` and `£350` read as the bare number.
- If the last separator is `.` or `,` followed by exactly 1-2 digits, it is the decimal separator:
  `85,00` = `85.00` = 85, `85.5` = 85.50.
- Every other separator is a thousands separator and must be followed by exactly 3 digits, with 1-3
  digits before the first one: `1,234.56` = `1.234,56` = `1 234,56` = 1234.56, and `85.001` = 85001.
- A run that breaks these rules is no number; one that contains spaces is split at the spaces and
  each piece read alone (`9001 9002` = 9001 and 9002). Dates and times are separate runs already
  (`2026-06-01` = 2026, 6, 1; `06:30` = 6, 30).
- A number is a whole token: `185.00` never contains 85.00.
- Known limit: a number followed by a space and exactly 3 digits joins them (`2 350.00` = 2350.00).

A `reply_must_include` item that looks like an amount (digits, optional decimal part) matches if any
number in the text equals it as a Decimal. Any other item (e.g. `airport` in dev-0004 and dev-0011)
matches as a case-insensitive substring.

## Diagnostics (not part of the metric)

Each `Grade` also records:

- `missing`: canonical gold items the model did not give; `extra`: canonical model items not in gold.
  Items are written like `change_flight(booking_ref=QX7KDM, ticket_id=900001, ...)`.
- `arg_diffs`: each missing item paired with an extra item of the same tool and identity, with the
  arguments that differ: `change_flight[ticket_id=900001] fee_amount: 65.00 != 45.00 (gold)`.
  Identity: per-ticket tools by `ticket_id`; refund and wallet credit by `booking_ref`; compensation
  claims by (`passenger_id`, `flight_id`); escalation by the tool alone. Paired items still count as
  missing and extra.
- `text_missing` (the `reply_must_include` items not found), `card_errors`, `format_warnings`.
- `actions_match` and `ask_for_ok` are null when the card is invalid (nothing to compare).

`Grade.reason()` gives one short line: `ok`, or what went wrong.

## CLI

```
uv run boarding-pass grade --trials <file.jsonl> [--split dev] [--out <grades.jsonl>]
```

Input: one JSON object per line, `{"task_id": "dev-0001", "trial": 1, "reply": "..."}` (`trial` may
be left out). Task ids are looked up in `--split` (all splits if omitted); an unknown id or a bad line
stops the run with an error naming the line, before anything is graded. The report prints one line
per trial (task, trial, correct, reason), then card valid n/N and resolution correct n/N overall and
per family, then the count of each format warning. `--out` writes one JSON line per trial with its
`Grade`. pass^k is not computed here; it comes with the harness.
