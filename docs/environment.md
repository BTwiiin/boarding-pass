# Environment: the database the support agent acts on

Each evaluation trial gets a **fresh in-memory DuckDB**: `schema.sql`, then the committed base world
(`data/seed/*.csv`), then a few task-specific rows (the task's **overlay**, plain SQL `INSERT` /
`UPDATE` statements). The agent reads and changes it only through tools. Grading compares the final
database with the expected one (SQL `EXCEPT` in both directions), so every value is deterministic and
every fact a rule depends on can be queried.

| What | Where |
|---|---|
| Schema (DDL) | `src/boarding_pass/env/schema.sql` |
| Seed generator | `src/boarding_pass/env/seed.py` → `boarding-pass env seed` |
| World loader | `src/boarding_pass/env/world.py` → `load_world(overlay=None)` |
| Invariants + coverage | `src/boarding_pass/env/checks.py` → `boarding-pass env check` |
| Tests | `tests/test_env.py` |

`load_world(overlay)`: a `Path` is read as a `.sql` file, a `str` is the SQL text itself. An overlay
that breaks a constraint raises a DuckDB error.

## Principle

The database holds facts (countries, coordinates, times, prices, what was done); classifications
derived from the law live only in test code, and later in the grader. For example, the database
stores an airport's country, not whether EU261 applies there: the agent has to work that out from
the documents. The one country -> area mapping (`EU261_COUNTRIES` = the 27 EU member states plus
IS, NO, CH; `UK_COUNTRIES` = GB; `area(country)` -> `eu` / `uk` / `other`) lives in
`src/boarding_pass/env/law_areas.py`. The seed generator and the coverage report (route types,
intra-EU distance bands, care thresholds) use it; tools, prompts and anything the agent sees must
never import it. Airports in places where the country code alone does not decide whether EU law
applies (overseas countries and territories, Gibraltar, the Faroe Islands, ...) are not added.

## Conventions

- **Times** are `TIMESTAMP` in UTC, to the minute. **Money** is `DECIMAL(10,2)` in the operating
  company's currency (HU, MT: EUR; UK: GBP). Columns not marked nullable below are `NOT NULL`.
- **Closed lists** (statuses, kinds, causes, currencies, reason codes) are `CHECK` constraints.
- **Primary and foreign keys** are declared, except `tickets.replaced_by` (see the DuckDB note below).
- **Tools never `DELETE` and never re-key a row.** A cancelled or changed row keeps its place and
  changes its `status`; anything else is a new row (see "How the write tools use the tables").
- **IDs** are sequential integers per table, starting at 1. Booking references are 6 characters
  from `A–Z` and `2–9` without `0 O 1 I`; PINs are 4 digits stored as text (some start with `0`).
- **Deterministic:** `seed.py` uses one `random.Random(20260601)` and Faker instances with fixed
  seeds; nothing reads the clock. Same code + same `uv.lock` → byte-identical CSVs (a test checks that
  the committed CSVs equal a fresh generation).
- **Reference date** `WORLD_DATE` = 2026-06-01 00:00 UTC. Task clocks sit near it. Flights run
  2026-04-15 to 2026-08-15; those before the world date have happened.
- **Placeholders, never real names:** company names are `{COMPANY_HU}`, `{COMPANY_UK}`,
  `{COMPANY_MT}`; flight numbers start with `{CARRIER_HU}`, `{CARRIER_UK}`, `{CARRIER_MT}`
  (e.g. `{CARRIER_HU}2004`). They are filled in at run time. The check fails on any other `{...}`.
- **Invented people:** Faker locales `pl_PL`, `hu_HU`, `ro_RO`, `en_GB`; emails only on
  `example.com`, `example.org`, `example.net`.
- **CSV format:** header row, UTF-8, `\n` line ends, rows sorted by primary key, empty field = NULL.

**DuckDB note (2.0.1).** DuckDB indexes foreign-key columns and runs an `UPDATE` of an indexed column
as delete + insert. That fails when another row references the row being updated: you cannot change a
key or foreign-key column of a ticket that has ancillaries or claims (deleting it fails too).
Updating ordinary columns of a referenced row (`status`, `seat`, a passenger's name, a flight's
times) works. So `tickets.replaced_by` carries no foreign key (checked in `checks.py` instead), and a
ticket is never moved to another passenger: a name change creates a new ticket (below).
`ancillaries.copied_from` does carry a foreign key: copies are inserted, never updated.

## How the write tools use the tables

The tools are in `src/boarding_pass/tools/write.py` (`AgentSession`, tests in `tests/test_write_tools.py`).
Each write is one transaction. A write is refused only when the data makes no sense (booking not
verified, ticket of another booking or not active, unknown fee row, a flight that cannot be boarded any
more, a token ticket given to someone else); the error is readable and nothing is written. A write that
breaks the policy (wrong amount, missed deadline, no yes) is carried out: the grader finds those, and an
error would give the rule away. `AgentSession.executed` lists the successful writes in order.

- **Flight change:** insert a new ticket (same passenger and direction, the new `flight_id`, the
  new `fare_paid`); set the old ticket's `status` to `changed` and its `replaced_by` to the new
  ticket; copy the old ticket's ancillaries to the new ticket (`copied_from` = the original, same
  kind, weight, price and `created_at`), and its seat if it has a seat ancillary (the seat
  number stays empty if it is taken on the new flight). Payments: the
  service fee and any `fare-difference`, never a charge for the copied ancillaries.
- **Name correction** (same person, name-1): update `passengers.first_name/last_name` in place;
  one `name_changes` row (`correction`) per ticket of that passenger the correction covers.
- **Name change** (a different person, name-2): insert a new `passengers` row on the same booking
  (`customer_id` NULL). For each chosen ticket: a new ticket for the new passenger with the same
  `flight_id`, `direction` and `fare_paid` and `subscription_id` NULL; the old ticket becomes
  `changed` with `replaced_by`; ancillaries and seat are copied as above; one `name_changes` row
  (`change`) with `ticket_id` = the **old** ticket. A name change is impossible after check-in
  (name-4) and token tickets are personal, so neither case arises.
  A correction or change made with one call for two tickets, or with one call each, leaves the same rows.
- **Cancellation, refund, credit, claim, escalation, verification:** status changes on existing
  rows plus new `payments`, `wallet_transactions`, `compensation_claims`, `escalations` or
  `verification_attempts` rows.

What the checks require of these shapes: `changed` ⇔ `replaced_by` set; the replacement is in the
same booking and direction; a copy equals its original and sits on the original ticket's
replacement; copies need no payment (each booking has exactly one ancillary charge per purchased,
non-copied ancillary); a seat is unique per flight among `active` tickets only (the `changed` ticket
keeps its seat); the `fare` charges keep matching the fares of the tickets bought with the booking
(replacements are skipped); for a `change` row, the replacement's passenger has the new name.

## Relationships

```mermaid
erDiagram
    companies ||--o{ flights : operates
    airports ||--o{ flights : "origin / destination"
    customers ||--o{ bookings : "books (booker)"
    customers ||--o{ subscriptions : holds
    customers ||--o{ wallet_transactions : "wallet of"
    customers |o--o{ passengers : "is (when the booker travels)"
    bookings ||--|{ passengers : lists
    bookings ||--o{ payments : "paid by"
    bookings |o--o{ wallet_transactions : "spent on"
    bookings ||--o{ compensation_claims : "claimed on"
    bookings |o--o{ escalations : about
    bookings ||--o{ verification_attempts : "verified against"
    passengers ||--|{ tickets : holds
    passengers ||--o{ compensation_claims : "for"
    flights ||--o{ tickets : "seat on"
    flights ||--o{ compensation_claims : "about"
    subscriptions |o--o{ tickets : "token for"
    tickets ||--o{ ancillaries : "extras"
    ancillaries |o--o{ ancillaries : "copied_from"
    tickets ||--o{ name_changes : "renamed by"
    tickets |o--o| tickets : "replaced_by (no FK)"
```

## Tables

### companies
The three operating companies: `hu`, `uk`, `mt`, with a placeholder name, the currency and the
`gcc_doc_id` of their conditions of carriage. Needed for "which company's terms apply" (the operating
company is on the flight) and for the currency of every amount (policy ref-5).

### airports
IATA code, city, ISO country (3166 alpha-2) and coordinates. The countries are what decides which
passenger-rights law applies (EU261, UK261 or both); the database does not say which (see
Principle). Coordinates give the great-circle distance that sets the compensation band.
35 airports: 20 EU, 3 NO/IS/CH, 6 UK, 6 other (Middle East, North Africa, Balkans outside the EU).

### flights
One row per departure: number, operating company, route, scheduled times, `status`
(`scheduled`, `delayed`, `cancelled`, `departed`, `arrived`), actual times, estimated times
(`estimated_dep`, `estimated_arr`: set exactly while a flight is `delayed`, i.e. delayed and not yet
departed; they decide care under EU261 Art. 6(1) and the refund option at 5 h, see below),
when passengers were told
of a cancellation (`cancellation_notice_at`), the `disruption_cause` and `current_fare` (today's
price of a new seat, used by `search_flights` and fare differences). Needed for delay and
cancellation compensation (arrival delay, notice given, distance, cause: extraordinary
circumstances), flight changes and the 14-day rule. Nullable: `actual_dep`, `actual_arr`,
`estimated_dep`, `estimated_arr`, `cancellation_notice_at`, `disruption_cause`.

### customers
The people who book: name and unique email. Bookers only; a passenger is a customer only when they
booked.

### subscriptions
The flight subscription (read-only; changes are escalated with reason `subscription`, esc-1 (g)):
plan country and type (`one_way`, `return`), 12-month period, invented fees in GBP for plan country
GB and EUR otherwise, `status`, `auto_renew`. Needed for the subscription hard cases: its terms
override the GCC, token tickets are personal, and the withdrawal rule in the first 14 days.

### bookings
`booking_ref`, the booker (`customer_id`), the support `pin`, currency, `status`, `created_at`. One
operating company per booking. `verify_identity(booking_ref, last_name, pin)` checks the **booker's**
last name (idv-1); only the verified booker may ask for a write (idv-5). `created_at` decides
"booked more or less than 14 days before departure".

### passengers
The people travelling on a booking. `customer_id` is set only when the passenger is the booker.
Needed for idv-5 (booker vs passenger), name rules (name-1 to name-5) and per-passenger amounts.

### tickets
One row per passenger per flight: `direction`, `fare_paid` (price on the ticket; differs between
passengers and from `current_fare`), `subscription_id` for token tickets (`fare_paid` = 0),
`status` (`active`, `cancelled`, `changed`), `replaced_by` (the new ticket after a flight change),
`seat`, `checked_in_at`. Needed for refunds (what was paid), flight changes, and name-4 (no name
change after check-in). Nullable: `subscription_id`, `replaced_by`, `seat`, `checked_in_at`.

### ancillaries
Extras on a ticket: `checked_bag` (with `weight_kg` 10, 20 or 32), `extra_onboard_bag`, `seat`.
`price` comes from the fee sheet: the `-booking` row if bought with the booking, the `-later` row if
bought afterwards. Needed for baggage questions and for which fees are refunded (ref-4).
`copied_from` (nullable) marks a copy made when its ticket was replaced (flight or name change): not
a new purchase, so no payment; it keeps the original's kind, weight, price and `created_at`.

### payments
Money in and out of a booking: `kind` (`charge`, `refund`), `method` (`card`, `wallet`), `amount`
(> 0), currency and `item`: a fee-sheet row id (e.g. `checked-bag-20kg-booking`) or `fare`,
`fare-difference`, `refund`. Fees live only in the fee sheet: a write tool records the amount the
agent computed, so a wrong fee shows up as a wrong final state. Every booking has `fare` charges equal
to its non-token fares (a booking paid only with tokens has none) plus one charge per ancillary.

### wallet_transactions
The customer's wallet: positive = credit, negative = spent (linked to the booking it paid for),
`expires_at` for credits (12 months, ref-2). Needed for refund vs wallet credit (ref-1, ref-2) and
for questions about the balance.

### name_changes
Empty in the base world. One row per ticket for every `correct_passenger_name` call, `kind`
`correction` (same person, name-1) or `change` (different person, name-2), old and new name. For a
change, `ticket_id` is the old (now `changed`) ticket.

### compensation_claims
Claims under `eu261` or `uk261` with amount, currency and `status` (`filed`, `paid`, `rejected`).
The base world holds a few, so "already claimed" can be tested; `file_compensation_claim` adds rows.

### escalations
Empty in the base world. `escalate_to_human` adds a row with a `reason_code` (esc-3, including
`subscription`) and a one-sentence summary.

### verification_attempts
Empty in the base world. One row per `verify_identity` call (`success`, `attempted_at`); counts
failed attempts for idv-3.

## What the base world contains

- **Routes:** 160 flights on 48 route pairs flown both ways. Every company has each plausible route
  type at least 3 times; UK-company flights always touch a UK airport. Near-threshold distances are
  present (e.g. 1,491 km, 1,522 km, 3,544 km, 3,557 km).
- **Disruptions:** ~75% on time, ~15% delayed, 10% cancelled. Arrival delays of past flights
  include 2:59 and exactly 3:00; cancellations include notice of exactly 14 and exactly 7 days. Both
  internal (technical, crew shortage) and external causes. Future cancellations were announced
  before the world date.
- **Upcoming delays:** 13 flights departing within 40 h of the world date are `delayed`, with
  estimated times. The expected departure delay is compared with the care thresholds of EU261
  Art. 6(1): (a) 2 h or more for flights of 1,500 km or less; (b) 3 h or more for all
  intra-Community flights of more than 1,500 km and all other flights between 1,500 and 3,500 km;
  (c) 4 h or more for all other flights (over 3,500 km and not intra-Community). Intra-Community =
  both airports in an EU261 country (so LPA-VIE, 3,544 km, uses 3 h). Each of the four groups has a delay
  just below and one exactly at its threshold (1:55 / 2:00, 2:55 / 3:00, 2:55 / 3:00, 3:55 / 4:00);
  group (c) also has 3:20 on a route with an EU airport (DXB-BUD), where (b) and (c) give different
  answers; two flights are delayed 5 h or more. Which regime (EU261 or UK261, whose point (b) is
  worded differently) applies to a flight is for the rule table. A few flights of each group are
  moved to just after the world date for this.
- **Bookings:** one-way and return, 1–4 passengers, booker travelling in ~70%; families share the
  booker's surname (Polish surnames agree with gender); some customers have several bookings; some
  unrelated customers share a last name. Every flight carries at least one booking. Nobody booked a
  flight after its cancellation was announced.
- **Check-in** only for flights departing within 48 h of the world date or earlier, never after
  departure; seats only for checked-in tickets or tickets with a seat ancillary, unique per flight.
- **Subscriptions:** token bookings depart from the plan country, are made at least 5 days ahead,
  avoid the terms' blackout dates, and some are made within the subscription's first 14 days; some
  carry a companion who pays a normal fare. A return plan normally books a return trip; a
  subscription in its first 14 days with no fitting return trip books a single flight (allowed by
  the terms, the second token goes unused).
- **Wallet:** goodwill credits, some expired, some partly spent on a later booking.
- **Claims:** a few already on file (EU261 and UK261, filed, paid, rejected) on clear-cut flights.

## Coverage (output of `boarding-pass env check`)

Route types (`eu->uk`, ...) and the intra-EU distinctions below are computed with
`law_areas.area(country)`, not read from the database.

```
flights per company x route type
  company      eu->eu     eu->uk     uk->eu  eu->other  other->eu  uk->other  other->uk
  hu               36          9          9          9          9          4          4
  mt               22          5          5          5          5          3          3
  uk                0         11         11          0          0          5          5
flights per EU261 distance band
  <= 1500 km 60 · 1500-3500 km 76 · > 3500 km intra-EU (eu->eu) 6 · > 3500 km other 18
flights per status
  scheduled 77 · delayed 13 · cancelled 16 · departed 0 · arrived 54
arrived flights per arrival delay (h:mm)
  < 0:15 (on time) 41 · 0:15-1:59 3 · 2:00-2:58 1 · 2:59 2 · 3:00 2 · 3:01-3:59 2 · >= 4:00 3
cancelled flights per notice given
  >= 14 days 6 · 7-13 days 5 · < 7 days 5
upcoming delay by band and threshold (expected departure delay, EU261 Art. 6(1))
  Art. 6(1)(a) <= 1500 km: below 2:00                 2
  Art. 6(1)(a) <= 1500 km: 2:00 or more               2
  Art. 6(1)(b) 1500-3500 km: below 3:00               2
  Art. 6(1)(b) 1500-3500 km: 3:00 or more             2
  Art. 6(1)(b) intra-EU > 3500 km: below 3:00         1
  Art. 6(1)(b) intra-EU > 3500 km: 3:00 or more       1
  Art. 6(1)(c) > 3500 km, not intra-EU: below 4:00    2
  Art. 6(1)(c) > 3500 km, not intra-EU: 4:00 or more  1
  5:00 or more (any band)                             2
  total upcoming delayed                              13
disrupted flights per cause
  airport_strike 3 · atc_restriction 3 · bird_strike 1 · crew_shortage 10 · political_unrest 2
  security 2 · technical 15 · weather 6
bookings
  total 262 · booker travels 191 · booker does not travel 71 · one-way 163 · return 99
  created < 14 days before departure 29 · >= 14 days 233 · PIN starting with 0: 28
  customers with several bookings 50 · last names shared by several customers 29
  bookings with a co-passenger sharing the booker's surname 99
subscriptions
  active 20 · terminated 5 · one_way plan 13 · return plan 12 · within first 14 days 5 · GBP 2
  token tickets 14 · token bookings 12 (3 made within the first 14 days, 3 with a paying companion)
wallet
  customers 19 · expired credits 8 · valid credits 13 · partly spent 7 · wallet payments 7
compensation claims
  filed 5 · paid 1 · rejected 1
ancillaries
  checked_bag 160 · extra_onboard_bag 77 · seat 139
rows per table
  companies 3 · airports 35 · flights 160 · customers 200 · subscriptions 25 · bookings 262
  passengers 441 · tickets 605 · ancillaries 376 · payments 636 · wallet_transactions 28
  name_changes 0 · compensation_claims 7 · escalations 0 · verification_attempts 0
```
