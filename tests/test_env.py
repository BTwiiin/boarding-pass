"""The support-agent environment: deterministic seed, world loader, overlays, invariants, coverage."""

from pathlib import Path

import duckdb
import pytest

from boarding_pass.env import checks
from boarding_pass.env.seed import SEED_DIR, TABLES, WORLD_DATE, generate, load_fees
from boarding_pass.env.world import load_world


@pytest.fixture(scope="module")
def fresh(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("seed")
    generate(out)
    return out


@pytest.fixture(scope="module")
def world():
    return load_world()


def test_generating_twice_gives_identical_csvs(fresh, tmp_path):
    generate(tmp_path)
    for table in TABLES:
        assert (tmp_path / f"{table}.csv").read_bytes() == (fresh / f"{table}.csv").read_bytes(), table


def test_committed_seed_equals_a_fresh_generation(fresh):
    for table in TABLES:
        committed = SEED_DIR / f"{table}.csv"
        assert committed.exists(), f"{committed} missing: run `boarding-pass env seed`"
        assert committed.read_bytes() == (fresh / f"{table}.csv").read_bytes(), (
            f"{table}.csv is stale: run `boarding-pass env seed`")


def test_csv_format(fresh):
    text = (fresh / "bookings.csv").read_bytes()
    assert b"\r" not in text and text.endswith(b"\n")
    assert text.decode("utf-8").splitlines()[0] == ",".join(TABLES["bookings"])


def test_world_passes_every_check(world):
    assert checks.invariant_problems(world) == []


def test_required_coverage_buckets_are_filled(world):
    assert checks.missing_coverage(world) == []


def test_pins_stay_text_with_leading_zeros(world):
    pins = [p for (p,) in world.execute("SELECT pin FROM bookings").fetchall()]
    assert all(isinstance(p, str) and len(p) == 4 for p in pins)
    assert any(p.startswith("0") for p in pins)


def test_fares_differ_per_flight(world):
    rows = world.execute("""
        SELECT count(*) FROM tickets t JOIN flights f USING (flight_id)
        WHERE t.subscription_id IS NULL AND t.fare_paid = f.current_fare""").fetchone()
    assert rows == (0,)
    dupes = world.execute("""
        SELECT flight_id, fare_paid FROM tickets WHERE subscription_id IS NULL
        GROUP BY ALL HAVING count(*) > 1""").fetchall()
    assert dupes == []


def test_check_in_only_close_to_departure(world):
    late = world.execute(f"""
        SELECT count(*) FROM tickets JOIN flights USING (flight_id)
        WHERE checked_in_at IS NOT NULL
          AND sched_dep > TIMESTAMP '{WORLD_DATE:%Y-%m-%d %H:%M:%S}' + INTERVAL 48 HOUR""").fetchone()
    assert late == (0,)


def test_sql_overlay_is_applied():
    con = load_world("""
        INSERT INTO escalations VALUES
            (1, NULL, 'customer_request', 'Customer asked for a human.', TIMESTAMP '2026-06-01 10:00:00');
        UPDATE flights SET status = 'delayed', disruption_cause = 'weather',
                           estimated_dep = sched_dep + INTERVAL 90 MINUTE,
                           estimated_arr = sched_arr + INTERVAL 90 MINUTE
        WHERE flight_id = (SELECT min(flight_id) FROM flights WHERE status = 'scheduled');
    """)
    assert con.execute("SELECT reason_code FROM escalations").fetchall() == [("customer_request",)]
    assert checks.invariant_problems(con) == []


def test_overlay_file_is_applied(tmp_path):
    sql = tmp_path / "overlay.sql"
    sql.write_text("INSERT INTO verification_attempts VALUES "
                   "(1, (SELECT min(booking_ref) FROM bookings), false, TIMESTAMP '2026-06-01 09:00:00');")
    con = load_world(sql)
    assert con.execute("SELECT success, attempted_at FROM verification_attempts").fetchone()[0] is False


def test_delayed_flight_without_estimates_is_caught():
    con = load_world("UPDATE flights SET status = 'delayed', disruption_cause = 'weather' "
                     "WHERE flight_id = (SELECT min(flight_id) FROM flights WHERE status = 'scheduled')")
    assert any(p.startswith("estimated times") for p in checks.invariant_problems(con))


# --- write shapes the tools will use (no DELETE, no re-keying of referenced rows) -------------------

NOW = "TIMESTAMP '2026-06-01 09:00:00'"


def _replace_ticket_sql(old: int, new_flight: int, new_passenger: str = "passenger_id") -> str:
    """Old ticket -> 'changed' + replaced_by; new ticket; ancillaries copied (no new payment).
    The seat moves only with a seat ancillary."""
    return f"""
        INSERT INTO tickets
            SELECT (SELECT max(ticket_id) + 1 FROM tickets), {new_passenger}, {new_flight}, direction, fare_paid,
                   NULL, 'active', NULL,
                   CASE WHEN EXISTS (SELECT 1 FROM ancillaries WHERE ticket_id = {old} AND kind = 'seat')
                        THEN seat END,
                   NULL
            FROM tickets WHERE ticket_id = {old};
        INSERT INTO ancillaries
            SELECT (SELECT max(ancillary_id) FROM ancillaries) + row_number() OVER (ORDER BY ancillary_id),
                   (SELECT max(ticket_id) FROM tickets), kind, weight_kg, price, created_at, ancillary_id
            FROM ancillaries WHERE ticket_id = {old};
        UPDATE tickets SET status = 'changed', replaced_by = (SELECT max(ticket_id) FROM tickets)
        WHERE ticket_id = {old};
    """


def _fee_payment_sql(ticket: int, item: str) -> str:
    return f"""
        INSERT INTO payments
            SELECT (SELECT max(payment_id) + 1 FROM payments), b.booking_ref, 'charge', 'card',
                   CASE b.currency WHEN 'EUR' THEN {{eur}} ELSE {{gbp}} END, b.currency, '{item}', {NOW}
            FROM tickets t JOIN passengers p USING (passenger_id) JOIN bookings b USING (booking_ref)
            WHERE t.ticket_id = {ticket};
    """


def _ticket_with_ancillaries(world, extra_where: str = "") -> tuple[int, int]:
    """(ticket_id, flight_id) of an active, non-token ticket on a scheduled flight that has a seat
    ancillary and at least one more ancillary."""
    return world.execute(f"""
        SELECT t.ticket_id, t.flight_id FROM tickets t JOIN flights f USING (flight_id)
        WHERE t.status = 'active' AND t.subscription_id IS NULL AND f.status = 'scheduled' {extra_where}
          AND EXISTS (SELECT 1 FROM ancillaries a WHERE a.ticket_id = t.ticket_id AND a.kind = 'seat')
          AND (SELECT count(*) FROM ancillaries a WHERE a.ticket_id = t.ticket_id) >= 2
        ORDER BY t.ticket_id LIMIT 1""").fetchone()


def test_flight_change_shape_keeps_invariants(world):
    """Flight change: new ticket on another flight of the same route; bags and seat move to it."""
    old, new_flight, seat = world.execute("""
        SELECT t.ticket_id, n.flight_id, t.seat FROM tickets t JOIN flights o USING (flight_id)
        JOIN flights n ON n.company = o.company AND n.origin = o.origin AND n.destination = o.destination
                      AND n.flight_id <> o.flight_id AND n.status = 'scheduled'
        WHERE t.status = 'active' AND t.subscription_id IS NULL AND o.status = 'scheduled'
          AND EXISTS (SELECT 1 FROM ancillaries a WHERE a.ticket_id = t.ticket_id AND a.kind = 'seat')
          AND (SELECT count(*) FROM ancillaries a WHERE a.ticket_id = t.ticket_id) >= 2
          AND NOT EXISTS (SELECT 1 FROM tickets x WHERE x.flight_id = n.flight_id AND x.seat = t.seat
                          AND x.status = 'active')
        ORDER BY t.ticket_id, n.flight_id LIMIT 1""").fetchone()
    fees = load_fees()["flight-change-online-early"]
    con = load_world(_replace_ticket_sql(old, new_flight)
                     + _fee_payment_sql(old, "flight-change-online-early").format(eur=fees["EUR"], gbp=fees["GBP"]))
    new = con.execute(f"SELECT replaced_by FROM tickets WHERE ticket_id = {old}").fetchone()[0]
    assert con.execute(f"SELECT flight_id, seat FROM tickets WHERE ticket_id = {new}").fetchone() == (new_flight, seat)
    n_old = con.execute(f"SELECT count(*) FROM ancillaries WHERE ticket_id = {old}").fetchone()
    assert con.execute(f"SELECT count(*) FROM ancillaries WHERE ticket_id = {new}").fetchone() == n_old
    assert checks.invariant_problems(con) == []


def test_name_change_shape_keeps_invariants(world):
    """Name change (different person): new passenger + new ticket on the same flight, ancillaries
    and seat copied, one name_changes row per chosen ticket pointing at the OLD ticket."""
    old, flight = _ticket_with_ancillaries(world, "AND t.checked_in_at IS NULL")
    fees = load_fees()["name-change-online"]
    sql = f"""
        INSERT INTO passengers
            SELECT (SELECT max(passenger_id) + 1 FROM passengers), p.booking_ref, NULL, 'Ada', 'Nowak'
            FROM tickets t JOIN passengers p USING (passenger_id) WHERE t.ticket_id = {old};
    """ + _replace_ticket_sql(old, flight, new_passenger="(SELECT max(passenger_id) FROM passengers)") + f"""
        INSERT INTO name_changes
            SELECT 1, {old}, 'change', p.first_name, p.last_name, 'Ada', 'Nowak', {NOW}
            FROM tickets t JOIN passengers p USING (passenger_id) WHERE t.ticket_id = {old};
    """ + _fee_payment_sql(old, "name-change-online").format(eur=fees["EUR"], gbp=fees["GBP"])
    con = load_world(sql)
    new = con.execute(f"SELECT replaced_by FROM tickets WHERE ticket_id = {old}").fetchone()[0]
    assert con.execute(f"""SELECT p.first_name, p.last_name, p.customer_id, t.flight_id FROM tickets t
                           JOIN passengers p USING (passenger_id) WHERE t.ticket_id = {new}""").fetchone() == (
        "Ada", "Nowak", None, flight)
    seats = con.execute(f"SELECT seat FROM tickets WHERE ticket_id IN ({old}, {new})").fetchall()
    assert seats[0] == seats[1] and seats[0][0] is not None  # 'changed' ticket keeps its seat; no clash
    assert checks.invariant_problems(con) == []


def test_name_correction_shape_keeps_invariants():
    """Name correction (same person): passenger updated in place, one row per ticket."""
    con = load_world(f"""
        INSERT INTO name_changes
            SELECT row_number() OVER (ORDER BY t.ticket_id), t.ticket_id, 'correction',
                   p.first_name, p.last_name, p.first_name, p.last_name || 'a', {NOW}
            FROM tickets t JOIN passengers p USING (passenger_id) WHERE p.passenger_id = 1;
        UPDATE passengers SET last_name = last_name || 'a' WHERE passenger_id = 1;
    """)
    assert con.execute("SELECT count(*) FROM name_changes").fetchone()[0] >= 1
    assert checks.invariant_problems(con) == []


def test_copied_ancillary_with_a_new_charge_is_caught(world):
    old, flight = _ticket_with_ancillaries(world)
    fees = load_fees()["seat-standard"]
    con = load_world(_replace_ticket_sql(old, flight)
                     + _fee_payment_sql(old, "seat-standard").format(eur=fees["EUR"], gbp=fees["GBP"]))
    assert any(p.startswith("ancillary charges") for p in checks.invariant_problems(con))


@pytest.mark.parametrize("bad_sql", [
    "INSERT INTO tickets VALUES (100000, 1, 999999, 'outbound', 10, NULL, 'active', NULL, NULL, NULL)",  # FK
    "INSERT INTO ancillaries VALUES (100000, 1, 'seat', NULL, 6, TIMESTAMP '2026-06-01 00:00:00', 999999)",  # FK
    "INSERT INTO payments VALUES (100000, (SELECT min(booking_ref) FROM bookings), 'charge', 'card', -5, "
    "'EUR', 'fare', TIMESTAMP '2026-06-01 00:00:00')",  # amount > 0
    "UPDATE flights SET status = 'lost' WHERE flight_id = 1",  # closed list
    "INSERT INTO customers VALUES (100000, 'A', 'B', (SELECT min(email) FROM customers))",  # unique email
])
def test_overlay_breaking_a_constraint_raises(bad_sql):
    with pytest.raises(duckdb.Error):
        load_world(bad_sql)


def test_checks_catch_a_broken_invariant():
    con = load_world("UPDATE tickets SET fare_paid = 5 WHERE ticket_id = "
                     "(SELECT min(ticket_id) FROM tickets WHERE subscription_id IS NOT NULL)")
    problems = checks.invariant_problems(con)
    assert any(p.startswith("token ticket") for p in problems)
    assert any(p.startswith("'fare' charges") for p in problems) is False  # token fares are not charged


def test_checks_catch_an_unknown_placeholder():
    con = load_world("UPDATE companies SET name = '{AIRLINE}' WHERE company = 'hu'")
    assert any(p.startswith("placeholder") for p in checks.invariant_problems(con))
