"""Invariant checks and the coverage report for a loaded world.

invariant_problems() returns one line per broken invariant (empty list = all good). coverage()
counts the world's rows per bucket; missing_coverage() lists the required buckets that are empty
(or below their minimum); coverage_report() formats the counts for `boarding-pass env check`.
None of these functions writes to the database.
"""

from __future__ import annotations

import re
from decimal import Decimal

import duckdb

from boarding_pass.env.law_areas import EU261_COUNTRIES, UK_COUNTRIES
from boarding_pass.env.seed import TABLES, WORLD_DATE, load_fees

ALLOWED_PLACEHOLDERS = {
    "{COMPANY_HU}", "{COMPANY_UK}", "{COMPANY_MT}", "{CARRIER_HU}", "{CARRIER_UK}", "{CARRIER_MT}",
}
EMAIL_DOMAINS = ("example.com", "example.org", "example.net")
NON_FEE_ITEMS = {"fare", "fare-difference", "refund"}
# Fee-sheet rows that buy an ancillary (one payment per ancillaries row).
ANCILLARY_ITEMS = r"checked-bag-(10|20|32)kg-(booking|later|airport)|extra-onboard-bag-(booking|later|airport)|seat-.+"
ROUTE_TYPES = ["eu->eu", "eu->uk", "uk->eu", "eu->other", "other->eu", "uk->other", "other->uk"]
# Route types that are plausible per company (every uk flight touches a UK airport).
REQUIRED_ROUTES = {
    "hu": ROUTE_TYPES,
    "mt": ROUTE_TYPES,
    "uk": ["eu->uk", "uk->eu", "uk->other", "other->uk"],
}
MIN_PER_ROUTE = 3



def _area_sql(country: str) -> str:
    """SQL for law_areas.area(): 'eu', 'uk' or 'other' from an ISO country column. The mapping
    is test-side knowledge and is never stored in the database."""
    eu = ", ".join(f"'{c}'" for c in sorted(EU261_COUNTRIES))
    uk = ", ".join(f"'{c}'" for c in sorted(UK_COUNTRIES))
    return f"(CASE WHEN {country} IN ({eu}) THEN 'eu' WHEN {country} IN ({uk}) THEN 'uk' ELSE 'other' END)"


# Facts per flight, used by the checks and the report. route_type uses the test-side law areas;
# distance = great circle (haversine, 6371 km).
FLIGHT_FACTS = f"""
SELECT f.*, {_area_sql('o.country')} || '->' || {_area_sql('d.country')} AS route_type,
       2 * 6371 * asin(sqrt(pow(sin(radians(d.lat - o.lat) / 2), 2)
           + cos(radians(o.lat)) * cos(radians(d.lat)) * pow(sin(radians(d.lon - o.lon) / 2), 2))) AS km,
       date_diff('minute', f.sched_arr, f.actual_arr) AS arr_delay_min,
       date_diff('minute', f.sched_dep, f.estimated_dep) AS est_dep_delay_min,
       f.sched_dep - f.cancellation_notice_at AS notice
FROM flights f JOIN airports o ON o.iata = f.origin JOIN airports d ON d.iata = f.destination
"""
TICKET_FACTS = """
SELECT t.*, p.booking_ref, p.customer_id AS passenger_customer_id, b.currency AS booking_currency,
       b.created_at AS booked_at, fl.company, fl.sched_dep
FROM tickets t JOIN passengers p USING (passenger_id) JOIN bookings b USING (booking_ref)
JOIN flights fl USING (flight_id)
"""


def _rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple]:
    return con.execute(sql).fetchall()


def _problem(name: str, rows: list[tuple], show: int = 3) -> list[str]:
    if not rows:
        return []
    examples = "; ".join(str(r) for r in rows[:show])
    return [f"{name}: {len(rows)} row(s), e.g. {examples}"]


def invariant_problems(con: duckdb.DuckDBPyConnection) -> list[str]:
    p: list[str] = []
    q = lambda sql: _rows(con, sql)  # noqa: E731

    # --- bookings and companies ---
    p += _problem("booking with flights of more than one company", q(f"""
        SELECT booking_ref, list(DISTINCT company) FROM ({TICKET_FACTS})
        GROUP BY booking_ref HAVING count(DISTINCT company) > 1"""))
    p += _problem("booking currency differs from the operating company's currency", q(f"""
        SELECT DISTINCT t.booking_ref, t.booking_currency, c.currency FROM ({TICKET_FACTS}) t
        JOIN companies c USING (company) WHERE t.booking_currency <> c.currency"""))
    p += _problem("booking_ref not 6 characters from A-Z/2-9 without O and I", q("""
        SELECT booking_ref FROM bookings WHERE NOT regexp_full_match(booking_ref, '[A-HJ-NP-Z2-9]{6}')"""))
    p += _problem("pin not exactly 4 digits", q(
        "SELECT booking_ref, pin FROM bookings WHERE NOT regexp_full_match(pin, '[0-9]{4}')"))
    p += _problem("booking created at or after its first departure", q(f"""
        SELECT booking_ref, min(booked_at), min(sched_dep) FROM ({TICKET_FACTS})
        GROUP BY booking_ref HAVING min(booked_at) >= min(sched_dep)"""))

    # --- flights ---
    p += _problem("scheduled arrival not after scheduled departure", q(
        "SELECT flight_id FROM flights WHERE sched_arr <= sched_dep"))
    p += _problem("actual arrival not after actual departure", q(
        "SELECT flight_id FROM flights WHERE actual_arr <= actual_dep"))
    p += _problem("actual times inconsistent with status", q("""
        SELECT flight_id, status, actual_dep, actual_arr FROM flights WHERE NOT CASE status
            WHEN 'arrived' THEN actual_dep IS NOT NULL AND actual_arr IS NOT NULL
            WHEN 'departed' THEN actual_dep IS NOT NULL AND actual_arr IS NULL
            ELSE actual_dep IS NULL AND actual_arr IS NULL END"""))
    p += _problem("cancellation_notice_at not set exactly for cancelled flights", q("""
        SELECT flight_id, status, cancellation_notice_at FROM flights
        WHERE (status = 'cancelled') <> (cancellation_notice_at IS NOT NULL)"""))
    p += _problem("cancellation notice not before scheduled departure", q(
        "SELECT flight_id FROM flights WHERE cancellation_notice_at >= sched_dep"))
    p += _problem("estimated times not set exactly for delayed flights", q("""
        SELECT flight_id, status, estimated_dep, estimated_arr FROM flights
        WHERE (status = 'delayed') <> (estimated_dep IS NOT NULL)
           OR (status = 'delayed') <> (estimated_arr IS NOT NULL)"""))
    p += _problem("estimated departure not after scheduled departure", q(
        "SELECT flight_id FROM flights WHERE estimated_dep <= sched_dep"))
    p += _problem("estimated arrival not after estimated departure", q(
        "SELECT flight_id FROM flights WHERE estimated_arr <= estimated_dep"))
    p += _problem("delayed or cancelled flight without a disruption cause", q("""
        SELECT flight_id, status FROM flights
        WHERE status IN ('delayed', 'cancelled') AND disruption_cause IS NULL"""))

    # --- tickets ---
    p += _problem("checked in after scheduled departure", q(f"""
        SELECT ticket_id, checked_in_at, sched_dep FROM ({TICKET_FACTS}) WHERE checked_in_at > sched_dep"""))
    p += _problem("token ticket with fare_paid <> 0 or passenger who is not the subscriber", q(f"""
        SELECT t.ticket_id, t.fare_paid, t.passenger_customer_id, s.customer_id FROM ({TICKET_FACTS}) t
        JOIN subscriptions s USING (subscription_id)
        WHERE t.fare_paid <> 0 OR t.passenger_customer_id IS DISTINCT FROM s.customer_id"""))
    p += _problem("token booking made less than 5 days (120 h) before departure", q(f"""
        SELECT ticket_id, booked_at, sched_dep FROM ({TICKET_FACTS})
        WHERE subscription_id IS NOT NULL AND booked_at > sched_dep - INTERVAL 120 HOUR"""))
    p += _problem("non-token ticket with fare_paid <= 0", q(
        "SELECT ticket_id FROM tickets WHERE subscription_id IS NULL AND fare_paid <= 0"))
    p += _problem("replaced_by does not point to an existing ticket", q("""
        SELECT t.ticket_id, t.replaced_by FROM tickets t LEFT JOIN tickets r ON r.ticket_id = t.replaced_by
        WHERE t.replaced_by IS NOT NULL AND r.ticket_id IS NULL"""))
    p += _problem("two active tickets hold the same seat on a flight", q("""
        SELECT flight_id, seat, count(*) FROM tickets WHERE seat IS NOT NULL AND status = 'active'
        GROUP BY flight_id, seat HAVING count(*) > 1"""))
    p += _problem("seat without check-in or a seat ancillary", q("""
        SELECT t.ticket_id FROM tickets t WHERE t.seat IS NOT NULL AND t.checked_in_at IS NULL
        AND NOT EXISTS (SELECT 1 FROM ancillaries a WHERE a.ticket_id = t.ticket_id AND a.kind = 'seat')"""))

    # --- replacements (flight change, name change) ---
    p += _problem("replaced_by set but status is not 'changed', or 'changed' without replaced_by", q("""
        SELECT ticket_id, status, replaced_by FROM tickets
        WHERE (status = 'changed') <> (replaced_by IS NOT NULL)"""))
    p += _problem("replacement ticket in another booking or direction", q(f"""
        SELECT o.ticket_id, o.booking_ref, n.booking_ref, o.direction, n.direction
        FROM ({TICKET_FACTS}) o JOIN ({TICKET_FACTS}) n ON n.ticket_id = o.replaced_by
        WHERE o.booking_ref <> n.booking_ref OR o.direction <> n.direction"""))
    p += _problem("copied ancillary differs from its original or is not on the replacement ticket", q("""
        SELECT c.ancillary_id, c.copied_from FROM ancillaries c
        JOIN ancillaries o ON o.ancillary_id = c.copied_from
        JOIN tickets ot ON ot.ticket_id = o.ticket_id
        WHERE c.kind <> o.kind OR c.weight_kg IS DISTINCT FROM o.weight_kg OR c.price <> o.price
           OR c.created_at <> o.created_at OR ot.replaced_by IS DISTINCT FROM c.ticket_id"""))
    p += _problem("name change whose old ticket is not 'changed' or whose new passenger has another name", q("""
        SELECT nc.name_change_id, ot.status, np.first_name, np.last_name, nc.new_first, nc.new_last
        FROM name_changes nc JOIN tickets ot ON ot.ticket_id = nc.ticket_id
        LEFT JOIN tickets nt ON nt.ticket_id = ot.replaced_by
        LEFT JOIN passengers np ON np.passenger_id = nt.passenger_id
        WHERE nc.kind = 'change' AND (ot.status <> 'changed' OR np.first_name IS DISTINCT FROM nc.new_first
                                      OR np.last_name IS DISTINCT FROM nc.new_last)"""))

    # --- money ---
    p += _fee_problems(con)
    p += _problem("payment currency differs from the booking currency", q("""
        SELECT payment_id FROM payments JOIN bookings b USING (booking_ref) WHERE payments.currency <> b.currency"""))
    # 'fare' charges = fares of the tickets bought with the booking (not tokens, not replacements).
    p += _problem("'fare' charges differ from the booking's fares", q(f"""
        WITH fares AS (
            SELECT booking_ref, sum(fare_paid) AS fares FROM ({TICKET_FACTS}) t
            WHERE subscription_id IS NULL
              AND NOT EXISTS (SELECT 1 FROM tickets o WHERE o.replaced_by = t.ticket_id)
            GROUP BY booking_ref),
        charged AS (
            SELECT booking_ref, sum(amount) AS charged FROM payments
            WHERE kind = 'charge' AND item = 'fare' GROUP BY booking_ref)
        SELECT b.booking_ref, coalesce(f.fares, 0), coalesce(c.charged, 0) FROM bookings b
        LEFT JOIN fares f USING (booking_ref) LEFT JOIN charged c USING (booking_ref)
        WHERE coalesce(f.fares, 0) <> coalesce(c.charged, 0)"""))
    p += _problem("wallet payments of a booking differ from the wallet spending linked to it", q("""
        WITH paid AS (SELECT booking_ref, sum(amount) AS a FROM payments
                      WHERE method = 'wallet' AND kind = 'charge' GROUP BY booking_ref),
             spent AS (SELECT booking_ref, -sum(amount) AS a FROM wallet_transactions
                       WHERE amount < 0 AND booking_ref IS NOT NULL GROUP BY booking_ref)
        SELECT booking_ref, paid.a, spent.a FROM paid FULL JOIN spent USING (booking_ref)
        WHERE paid.a IS DISTINCT FROM spent.a"""))
    p += _problem("wallet balance below zero", q("""
        SELECT customer_id, currency, sum(amount) FROM wallet_transactions
        GROUP BY customer_id, currency HAVING sum(amount) < 0"""))

    # --- text ---
    p += _text_problems(con)
    return p


def _fee_problems(con: duckdb.DuckDBPyConnection) -> list[str]:
    fees = load_fees()
    problems: list[str] = []
    bad = []
    for aid, kind, weight, price, currency in _rows(con, """
            SELECT a.ancillary_id, a.kind, a.weight_kg, a.price, b.currency FROM ancillaries a
            JOIN tickets USING (ticket_id) JOIN passengers USING (passenger_id) JOIN bookings b USING (booking_ref)
            WHERE a.copied_from IS NULL  -- a copy matches the fee sheet through its original
            ORDER BY a.ancillary_id"""):
        if (kind == "checked_bag") != (weight is not None):
            bad.append((aid, kind, weight, "weight_kg must be set for checked bags only"))
            continue
        if kind == "checked_bag":
            ids = [f"checked-bag-{weight}kg-{t}" for t in ("booking", "later", "airport")]
        elif kind == "extra_onboard_bag":
            ids = [f"extra-onboard-bag-{t}" for t in ("booking", "later", "airport")]
        else:
            ids = ["seat-standard", "seat-extra-legroom", "seat-airport"]
        if price not in {fees[i][currency] for i in ids}:
            bad.append((aid, kind, weight, price, currency))
    problems += _problem("ancillary price not on the fee sheet", bad)
    bad = []
    for pid, item, amount, currency in _rows(con, "SELECT payment_id, item, amount, currency FROM payments"):
        if item in NON_FEE_ITEMS:
            continue
        if item not in fees:
            bad.append((pid, item, "unknown item"))
        elif amount != fees[item][currency]:
            bad.append((pid, item, amount, currency, fees[item][currency]))
    problems += _problem("payment item unknown or amount differs from the fee sheet", bad)
    # One charge per purchased ancillary; copies (flight or name change) are not new purchases.
    problems += _problem("ancillary charges of a booking differ from its purchased (non-copied) ancillaries",
                         _rows(con, f"""
        WITH bought AS (
            SELECT p.booking_ref, count(*) AS n, sum(a.price) AS total FROM ancillaries a
            JOIN tickets USING (ticket_id) JOIN passengers p USING (passenger_id)
            WHERE a.copied_from IS NULL GROUP BY 1),
        charged AS (
            SELECT booking_ref, count(*) AS n, sum(amount) AS total FROM payments
            WHERE kind = 'charge' AND regexp_full_match(item, '{ANCILLARY_ITEMS}') GROUP BY 1)
        SELECT booking_ref, b.n, b.total, c.n, c.total FROM bought b FULL JOIN charged c USING (booking_ref)
        WHERE b.n IS DISTINCT FROM c.n OR b.total IS DISTINCT FROM c.total"""))
    return problems


def _text_problems(con: duckdb.DuckDBPyConnection) -> list[str]:
    placeholder = re.compile(r"\{[^{}]*\}")
    bad_placeholders, bad_emails = [], []
    columns = _rows(con, """
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema = 'main' AND data_type = 'VARCHAR' ORDER BY table_name, ordinal_position""")
    for table, column in columns:
        for (value,) in _rows(con, f'SELECT DISTINCT "{column}" FROM {table} WHERE "{column}" LIKE \'%{{%\''):
            for token in placeholder.findall(value):
                if token not in ALLOWED_PLACEHOLDERS:
                    bad_placeholders.append((table, column, token))
            if "{" in placeholder.sub("", value) or "}" in placeholder.sub("", value):
                bad_placeholders.append((table, column, value))
    for cid, email in _rows(con, "SELECT customer_id, email FROM customers"):
        if email.rsplit("@", 1)[-1] not in EMAIL_DOMAINS:
            bad_emails.append((cid, email))
    return (_problem("placeholder other than the six allowed ones", bad_placeholders)
            + _problem("email outside example.com/.org/.net", bad_emails))


# ---------------------------------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------------------------------

DELAY_BUCKETS = ["< 0:15 (on time)", "0:15-1:59", "2:00-2:58", "2:59", "3:00", "3:01-3:59", ">= 4:00"]
NOTICE_BUCKETS = [">= 14 days", "7-13 days", "< 7 days"]
DISTANCE_BANDS = ["<= 1500 km", "1500-3500 km", "> 3500 km intra-EU (eu->eu)", "> 3500 km other"]
# Upcoming delayed flights by expected departure delay vs the care threshold of EU261 Art. 6(1):
# (a) 2 h for flights of 1,500 km or less; (b) 3 h for all intra-Community flights of more than
# 1,500 km and all other flights between 1,500 and 3,500 km; (c) 4 h for all other flights (over
# 3,500 km and not intra-Community). Intra-Community = both airports in an EU261 country (eu->eu).
UPCOMING_BUCKETS = [
    "Art. 6(1)(a) <= 1500 km: below 2:00", "Art. 6(1)(a) <= 1500 km: 2:00 or more",
    "Art. 6(1)(b) 1500-3500 km: below 3:00", "Art. 6(1)(b) 1500-3500 km: 3:00 or more",
    "Art. 6(1)(b) intra-EU > 3500 km: below 3:00", "Art. 6(1)(b) intra-EU > 3500 km: 3:00 or more",
    "Art. 6(1)(c) > 3500 km, not intra-EU: below 4:00", "Art. 6(1)(c) > 3500 km, not intra-EU: 4:00 or more",
    "5:00 or more (any band)", "total upcoming delayed",
]



def coverage(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, int]]:
    """Counts per bucket. Flight buckets count flights; the others count what their name says."""
    q = lambda sql: _rows(con, sql)  # noqa: E731
    cov: dict[str, dict[str, int]] = {}

    routes = {f"{c} {r}": 0 for c in ("hu", "mt", "uk") for r in ROUTE_TYPES}
    for company, route_type, n in q(f"SELECT company, route_type, count(*) FROM ({FLIGHT_FACTS}) GROUP BY ALL"):
        routes[f"{company} {route_type}"] = n
    cov["flights per company x route type"] = routes

    bands = dict.fromkeys(DISTANCE_BANDS, 0)
    for band, n in q(f"""SELECT CASE WHEN km <= 1500 THEN '{DISTANCE_BANDS[0]}'
                                 WHEN km <= 3500 THEN '{DISTANCE_BANDS[1]}'
                                 WHEN route_type = 'eu->eu' THEN '{DISTANCE_BANDS[2]}'
                                 ELSE '{DISTANCE_BANDS[3]}' END, count(*)
                          FROM ({FLIGHT_FACTS}) GROUP BY ALL"""):
        bands[band] = n
    cov["flights per EU261 distance band"] = bands

    status = {s: 0 for s in ("scheduled", "delayed", "cancelled", "departed", "arrived")}
    for s, n in q("SELECT status, count(*) FROM flights GROUP BY ALL"):
        status[s] = n
    cov["flights per status"] = status

    delays = dict.fromkeys(DELAY_BUCKETS, 0)
    for (m,) in q(f"SELECT arr_delay_min FROM ({FLIGHT_FACTS}) WHERE status = 'arrived'"):
        delays[_delay_bucket(m)] += 1
    cov["arrived flights per arrival delay (h:mm)"] = delays

    notices = dict.fromkeys(NOTICE_BUCKETS, 0)
    for b, n in q(f"""SELECT CASE WHEN notice >= INTERVAL 14 DAY THEN '{NOTICE_BUCKETS[0]}'
                              WHEN notice >= INTERVAL 7 DAY THEN '{NOTICE_BUCKETS[1]}'
                              ELSE '{NOTICE_BUCKETS[2]}' END, count(*)
                       FROM ({FLIGHT_FACTS}) WHERE status = 'cancelled' GROUP BY ALL"""):
        notices[b] = n
    cov["cancelled flights per notice given"] = notices

    upcoming = dict.fromkeys(UPCOMING_BUCKETS, 0)
    for km, route_type, m in q(
            f"SELECT km, route_type, est_dep_delay_min FROM ({FLIGHT_FACTS}) WHERE status = 'delayed'"):
        if km <= 1500:
            band, threshold = 0, 120  # (a)
        elif km <= 3500:
            band, threshold = 1, 180  # (b), any flight of 1,500-3,500 km
        elif route_type == "eu->eu":
            band, threshold = 2, 180  # (b), intra-Community over 3,500 km
        else:
            band, threshold = 3, 240  # (c)
        upcoming[UPCOMING_BUCKETS[2 * band + (m >= threshold)]] += 1
        upcoming[UPCOMING_BUCKETS[8]] += m >= 300
        upcoming[UPCOMING_BUCKETS[9]] += 1
    cov["upcoming delay by band and threshold"] = upcoming

    causes: dict[str, int] = {}
    for cause, n in q("SELECT disruption_cause, count(*) FROM flights WHERE disruption_cause IS NOT NULL "
                      "GROUP BY ALL ORDER BY 1"):
        causes[cause] = n
    cov["disrupted flights per cause"] = causes

    (travels, not_travels, one_way, ret, lead_short, lead_long, pin0, multi, shared, families,
     n_bookings) = q(f"""
        WITH b AS (
            SELECT b.booking_ref, b.customer_id, b.pin, b.created_at,
                   EXISTS (SELECT 1 FROM passengers p WHERE p.booking_ref = b.booking_ref
                           AND p.customer_id = b.customer_id) AS booker_travels,
                   (SELECT count(DISTINCT flight_id) FROM ({TICKET_FACTS}) t
                    WHERE t.booking_ref = b.booking_ref) AS legs,
                   (SELECT min(sched_dep) FROM ({TICKET_FACTS}) t WHERE t.booking_ref = b.booking_ref) AS first_dep
            FROM bookings b)
        SELECT count(*) FILTER (booker_travels), count(*) FILTER (NOT booker_travels),
               count(*) FILTER (legs = 1), count(*) FILTER (legs = 2),
               count(*) FILTER (first_dep - created_at < INTERVAL 14 DAY),
               count(*) FILTER (first_dep - created_at >= INTERVAL 14 DAY),
               count(*) FILTER (pin LIKE '0%'),
               (SELECT count(*) FROM (SELECT customer_id FROM bookings GROUP BY 1 HAVING count(*) > 1)),
               (SELECT count(*) FROM (SELECT last_name FROM customers GROUP BY 1 HAVING count(*) > 1)),
               (SELECT count(DISTINCT p.booking_ref) FROM passengers p JOIN bookings bk USING (booking_ref)
                JOIN customers c ON c.customer_id = bk.customer_id
                WHERE p.customer_id IS NULL AND p.last_name = c.last_name),
               count(*)
        FROM b""")[0]
    cov["bookings"] = {
        "total": n_bookings, "booker travels": travels, "booker does not travel": not_travels,
        "one-way": one_way, "return": ret, "created < 14 days before departure": lead_short,
        "created >= 14 days before departure": lead_long, "PIN starting with 0": pin0,
        "customers with several bookings": multi, "last names shared by several customers": shared,
        "bookings with a co-passenger sharing the booker's surname": families,
    }

    world = f"TIMESTAMP '{WORLD_DATE:%Y-%m-%d %H:%M:%S}'"
    s = q(f"""
        SELECT count(*) FILTER (status = 'active'), count(*) FILTER (status = 'terminated'),
               count(*) FILTER (plan_type = 'one_way'), count(*) FILTER (plan_type = 'return'),
               count(*) FILTER (status = 'active' AND {world} - start_date < INTERVAL 14 DAY),
               count(*) FILTER (currency = 'GBP')
        FROM subscriptions""")[0]
    t = q(f"""
        SELECT count(*), count(DISTINCT booking_ref),
               count(DISTINCT booking_ref) FILTER (t.booked_at < s.start_date + INTERVAL 14 DAY),
               count(DISTINCT booking_ref) FILTER (EXISTS (
                   SELECT 1 FROM passengers p WHERE p.booking_ref = t.booking_ref AND p.customer_id IS NULL))
        FROM ({TICKET_FACTS}) t JOIN subscriptions s USING (subscription_id)""")[0]
    cov["subscriptions"] = {
        "active": s[0], "terminated": s[1], "one_way plan": s[2], "return plan": s[3],
        "active, within first 14 days at world date": s[4], "GBP (plan country GB)": s[5],
        "token tickets": t[0], "token bookings": t[1],
        "token bookings made within the first 14 days of the subscription": t[2],
        "token bookings with a paying companion": t[3],
    }

    w = q(f"""
        SELECT count(DISTINCT customer_id),
               count(*) FILTER (amount > 0 AND expires_at < {world}),
               count(*) FILTER (amount > 0 AND (expires_at IS NULL OR expires_at >= {world})),
               count(*) FILTER (amount < 0),
               (SELECT count(*) FROM payments WHERE method = 'wallet')
        FROM wallet_transactions""")[0]
    cov["wallet"] = {
        "customers with wallet transactions": w[0], "expired credits": w[1], "valid credits": w[2],
        "spending transactions (partly spent credit)": w[3], "wallet payments": w[4],
    }

    cov["compensation claims"] = {st: n for st, n in q(
        "SELECT status, count(*) FROM compensation_claims GROUP BY ALL ORDER BY 1")}
    cov["ancillaries"] = {k: n for k, n in q("SELECT kind, count(*) FROM ancillaries GROUP BY ALL ORDER BY 1")}
    cov["rows per table"] = {tbl: q(f"SELECT count(*) FROM {tbl}")[0][0] for tbl in TABLES}
    return cov


def _delay_bucket(minutes: int) -> str:
    if minutes < 15:
        return DELAY_BUCKETS[0]
    if minutes < 120:
        return DELAY_BUCKETS[1]
    if minutes < 179:
        return DELAY_BUCKETS[2]
    if minutes == 179:
        return DELAY_BUCKETS[3]
    if minutes == 180:
        return DELAY_BUCKETS[4]
    if minutes < 240:
        return DELAY_BUCKETS[5]
    return DELAY_BUCKETS[6]


# Buckets that must hold at least one row (route cells: at least MIN_PER_ROUTE flights).
REQUIRED = {
    "flights per EU261 distance band": DISTANCE_BANDS,
    "arrived flights per arrival delay (h:mm)": DELAY_BUCKETS[1:2] + DELAY_BUCKETS[3:],
    "cancelled flights per notice given": NOTICE_BUCKETS,
    "upcoming delay by band and threshold": UPCOMING_BUCKETS[:8],
    "bookings": ["booker travels", "booker does not travel", "one-way", "return",
                 "created < 14 days before departure", "created >= 14 days before departure",
                 "PIN starting with 0", "customers with several bookings",
                 "last names shared by several customers",
                 "bookings with a co-passenger sharing the booker's surname"],
    "subscriptions": ["active", "terminated", "one_way plan", "return plan",
                      "active, within first 14 days at world date", "token tickets",
                      "token bookings made within the first 14 days of the subscription"],
    "wallet": ["expired credits", "valid credits", "spending transactions (partly spent credit)"],
}


def missing_coverage(con: duckdb.DuckDBPyConnection, cov: dict | None = None) -> list[str]:
    cov = cov or coverage(con)
    missing = []
    for company, types in REQUIRED_ROUTES.items():
        for r in types:
            n = cov["flights per company x route type"][f"{company} {r}"]
            if n < MIN_PER_ROUTE:
                missing.append(f"flights per company x route type / {company} {r}: {n} < {MIN_PER_ROUTE}")
    for section, keys in REQUIRED.items():
        for key in keys:
            if cov[section].get(key, 0) < 1:
                missing.append(f"{section} / {key}: empty")
    for key, least in ((UPCOMING_BUCKETS[8], 2), (UPCOMING_BUCKETS[9], 12)):
        n = cov["upcoming delay by band and threshold"][key]
        if n < least:
            missing.append(f"upcoming delay by band and threshold / {key}: {n} < {least}")
    if sum(cov["compensation claims"].values()) < 1:
        missing.append("compensation claims: none")
    if not ({"technical", "crew_shortage"} & set(cov["disrupted flights per cause"])
            and set(cov["disrupted flights per cause"]) - {"technical", "crew_shortage"}):
        missing.append("disrupted flights per cause: need both internal and external causes")
    return missing


def coverage_report(con: duckdb.DuckDBPyConnection, cov: dict | None = None) -> list[str]:
    cov = cov or coverage(con)
    lines = []
    routes = cov["flights per company x route type"]
    lines.append("flights per company x route type")
    lines.append("  " + "company".ljust(8) + "".join(r.rjust(11) for r in ROUTE_TYPES))
    for c in ("hu", "mt", "uk"):
        lines.append("  " + c.ljust(8) + "".join(str(routes[f"{c} {r}"]).rjust(11) for r in ROUTE_TYPES))
    for section, counts in cov.items():
        if section == "flights per company x route type":
            continue
        lines.append(section)
        width = max((len(k) for k in counts), default=0)
        for key, n in counts.items():
            lines.append(f"  {key.ljust(width)}  {n}")
    return lines
