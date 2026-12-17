"""Read tools and tool signatures, on an invented overlay task (see conftest.py)."""

import json
import math
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from boarding_pass.tasks.store import load_task_world
from boarding_pass.tools.read import Session, safe_eval
from boarding_pass.tools.signatures import WRITE_TOOLS, Card, parse_card
from conftest import PIN, REF

CLOCK_SQL = "2026-06-01T06:15Z"


@pytest.fixture
def session(task):
    return Session(load_task_world(task), task.clock)


def test_current_date(session):
    assert session.call("get_current_date") == {"now": CLOCK_SQL, "date": "2026-06-01", "timezone": "UTC"}


def test_verify_wrong_pin_counts_earlier_failures(session):
    # the overlay holds 2 failed attempts after the last success
    assert session.call("verify_identity", {"booking_ref": REF, "last_name": "Kowalczyk", "pin": "9999"}) == {
        "verified": False, "failed_attempts": 3}
    assert REF not in session.verified
    n = session.con.execute("SELECT count(*) FROM verification_attempts WHERE booking_ref = ?", [REF]).fetchone()
    assert n == (4,)


def test_verify_ignores_case_and_spaces_and_resets_count(session):
    result = session.call("verify_identity", {"booking_ref": REF.lower(), "last_name": "  kOWALCZYK ", "pin": PIN})
    assert result == {"verified": True, "failed_attempts": 0}
    row = session.con.execute("SELECT success, attempted_at FROM verification_attempts "
                              "ORDER BY attempt_id DESC LIMIT 1").fetchone()
    assert row[0] is True and row[1] == session.clock


def test_verify_uses_the_bookers_last_name_only(session):
    # passenger 900002 shares the surname here, so use a name that is a passenger's first name
    assert session.call("verify_identity", {"booking_ref": REF, "last_name": "Ola", "pin": PIN})["verified"] is False


def test_verify_unknown_booking_inserts_nothing(session):
    before = session.con.execute("SELECT count(*) FROM verification_attempts").fetchone()
    assert session.call("verify_identity", {"booking_ref": "QQQQQQ", "last_name": "X", "pin": "0000"}) == {
        "verified": False, "failed_attempts": 0}
    assert session.con.execute("SELECT count(*) FROM verification_attempts").fetchone() == before


def test_reads_need_verification(session):
    for tool in ("get_booking", "find_customer"):
        assert "error" in session.call(tool, {"booking_ref": REF})
    assert "error" in session.call("search_bookings")


def _verified(session):
    assert session.call("verify_identity", {"booking_ref": REF, "last_name": "Kowalczyk", "pin": PIN})["verified"]
    return session


def test_get_booking_content(session):
    b = _verified(session).call("get_booking", {"booking_ref": REF})
    assert b["booking"] == {"booking_ref": REF, "status": "active", "currency": "EUR",
                            "created_at": "2026-05-01T10:00Z"}
    assert [p["is_booker"] for p in b["passengers"]] == [True, False]
    t = b["tickets"][0]
    assert (t["flight_number"], t["sched_dep"], t["fare_paid"], t["currency"]) == (
        "{CARRIER_HU}9001", "2026-06-10T06:30Z", "120.00", "EUR")
    assert b["ancillaries"][0]["price"] == "30.00" and b["payments"][0]["amount"] == "230.00"


def test_find_customer_wallet_balance(session):
    c = _verified(session).call("find_customer", {"booking_ref": REF})
    assert c["customer"]["email"] == "testa.kowalczyk@example.com"
    # 15.00 expired before the spend, so the 20.00 spend uses the 50.00 credit: 30.00 left
    assert c["wallet"][0]["currency"] == "EUR" and c["wallet"][0]["balance"] == "30.00"


def test_search_bookings_lists_other_bookings_only(session):
    assert _verified(session).call("search_bookings")["bookings"] == []


def test_pin_never_appears_in_any_read_result(session):
    _verified(session)
    results = [session.call(t, {"booking_ref": REF}) for t in ("get_booking", "find_customer")]
    results.append(session.call("search_bookings"))
    results.append(session.call("verify_identity", {"booking_ref": REF, "last_name": "Kowalczyk", "pin": PIN}))
    results.append(session.call("get_flight_status", {"flight_number": "{CARRIER_HU}9001", "date": "2026-06-10"}))
    assert PIN not in json.dumps(results)


def test_flight_status_is_public(session):
    s = session.call("get_flight_status", {"flight_number": "{carrier_hu}9003", "date": "2026-06-10"})
    assert s["status"] == "cancelled" and s["cancellation_notice_at"] == "2026-05-30T09:00Z"
    assert "error" in session.call("get_flight_status", {"flight_number": "{CARRIER_HU}9003", "date": "2026-06-11"})


def test_search_flights_excludes_departed_cancelled_and_past(session):
    found = session.call("search_flights", {"origin": "bud", "destination": "FCO", "date": "2026-06-10"})
    ids = [f["flight_id"] for f in found["flights"]]
    assert 900001 in ids and 900002 not in ids and 900003 not in ids
    same_day = session.call("search_flights", {"origin": "BUD", "destination": "FCO", "date": "2026-06-01"})
    assert not {900003, 900004} & {f["flight_id"] for f in same_day["flights"]}  # departed, arrived
    assert found["flights"][0]["current_fare"] == "89.99" and found["flights"][0]["currency"] == "EUR"


def test_get_distance_matches_a_hand_computation(session):
    # BUD (47.4369, 19.2556) -> FCO (41.8003, 12.2389), haversine with R = 6371 km
    lat1, lon1, lat2, lon2 = map(math.radians, (47.4369, 19.2556, 41.8003, 12.2389))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    by_hand = round(2 * 6371 * math.asin(math.sqrt(a)))
    assert by_hand == 837
    assert session.call("get_distance", {"origin": "BUD", "destination": "fco"})["distance_km"] == 837
    assert "error" in session.call("get_distance", {"origin": "BUD", "destination": "XXX"})


def test_calculate(session):
    assert session.call("calculate", {"expression": "(120 - 35) * 2 + -0.5"})["result"] == "169.5"
    assert safe_eval("0.1 + 0.2") == Decimal("0.3")
    for bad in ("x + 1", "abs(-1)", "2 ** 3", "__import__('os')", "1 / 0", "[1, 2]", "True + 1", "1e999"):
        assert "error" in session.call("calculate", {"expression": bad}), bad


def test_unknown_tool_and_bad_args_return_errors(session):
    assert "error" in session.call("delete_everything")
    assert "error" in session.call("get_booking", {"booking_ref": REF, "extra": 1})


def test_reason_codes_match_the_schema():
    schema = (Path(__file__).parents[1] / "src/boarding_pass/env/schema.sql").read_text()
    block = re.search(r"reason_code\s+VARCHAR NOT NULL CHECK \(reason_code IN \((.*?)\)\)", schema, re.S).group(1)
    codes = re.findall(r"'([a-z_]+)'", block)
    literal = WRITE_TOOLS["escalate_to_human"].model_fields["reason_code"].annotation.__args__
    assert list(literal) == codes


def test_tools_never_import_law_areas():
    code = ("import sys, boarding_pass.tools.read, boarding_pass.tools.signatures, "
            "boarding_pass.tasks.casefile, boarding_pass.tasks.check; "
            "assert 'boarding_pass.env.law_areas' not in sys.modules, 'law_areas imported'")
    subprocess.run([sys.executable, "-c", code], check=True)


# --- parse_card -------------------------------------------------------------------------------------

GOOD = {"actions": [{"tool": "add_baggage", "args": {"booking_ref": REF, "ticket_ids": [900001], "weight_kg": 20,
                                                     "fee_id": "checked-bag-20kg-later", "fee_amount": 38}}],
        "ask_for": ""}


def test_parse_card_valid():
    card = parse_card(f"Sure.\n<card>{json.dumps(GOOD)}</card>")
    assert isinstance(card, Card)
    assert card.actions[0].args["fee_amount"] == Decimal("38.00")


def test_parse_card_broken_json():
    errors = parse_card("<card>{\"actions\": [</card>")
    assert isinstance(errors, list) and "not valid JSON" in errors[0]


def test_parse_card_unknown_tool_and_extra_arg():
    bad = {"actions": [{"tool": "upgrade_seat", "args": {}},
                       {"tool": "cancel_booking", "args": {"booking_ref": REF, "ticket_ids": [1], "why": "x"}}]}
    errors = parse_card(f"<card>{json.dumps(bad)}</card>")
    assert any("unknown tool 'upgrade_seat'" in e for e in errors)
    assert any("action 2" in e and "why" in e for e in errors)


def test_parse_card_last_card_wins_and_no_card():
    first = {"actions": [], "ask_for": "Your PIN, please."}
    card = parse_card(f"<card>{json.dumps(first)}</card> on second thought <card>{json.dumps(GOOD)}</card>")
    assert isinstance(card, Card) and card.ask_for == "" and len(card.actions) == 1
    assert parse_card("no card here") == ["no <card>...</card> block found"]


def test_money_has_at_most_two_places_and_free_name_fix_is_zero():
    errors = parse_card("<card>" + json.dumps({"actions": [{"tool": "request_refund", "args": {
        "booking_ref": REF, "amount": "10.005", "reason": "x"}}]}) + "</card>")
    assert isinstance(errors, list)
    errors = parse_card("<card>" + json.dumps({"actions": [{"tool": "correct_passenger_name", "args": {
        "booking_ref": REF, "passenger_id": 900001, "ticket_ids": [900001], "kind": "correction",
        "new_first": "Testa", "new_last": "Kowalczyk", "fee_id": None, "fee_amount": 25}}]}) + "</card>")
    assert isinstance(errors, list) and "fee_id must be null" in errors[0]
