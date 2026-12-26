"""Write tools, on the invented overlay task (conftest.py) and on every dev task's gold actions."""

import subprocess
import sys

import pytest

from boarding_pass.env.checks import invariant_problems
from boarding_pass.env.layout import TABLES
from boarding_pass.tasks.store import load_task_world, load_tasks
from boarding_pass.tools.write import AgentSession
from conftest import OVERLAY, PIN, REF, make_task

T1, T2 = 900001, 900002  # one ticket each for passengers 900001 (has a 20 kg bag) and 900002
NEW_FLIGHT = 900005
FEE = "flight-change-online-early"


def open_session(task, verify=True) -> AgentSession:
    s = AgentSession(load_task_world(task), task.clock)
    if verify:
        assert s.call("verify_identity", {"booking_ref": REF, "last_name": "Kowalczyk", "pin": PIN})["verified"]
    return s


def world(**rows) -> dict:
    """The shared overlay plus a second bookable flight and any extra rows."""
    flight = {**OVERLAY["flights"][0], "flight_id": NEW_FLIGHT, "flight_number": "{CARRIER_HU}9009",
              "sched_dep": "2026-06-12 06:30:00", "sched_arr": "2026-06-12 08:10:00"}
    extra = {"flights": [flight], **rows}
    return {t: OVERLAY.get(t, []) + extra.get(t, []) for t in {*OVERLAY, *extra}}


@pytest.fixture
def s():
    return open_session(make_task(overlay=world()))


def state(session) -> dict:
    return {t: session.con.execute(f"SELECT * FROM {t} ORDER BY ALL").fetchall() for t in TABLES}


def new_problems(session) -> list[str]:
    """Broken invariants the untouched world does not have (the shared overlay breaks one itself)."""
    before = invariant_problems(load_task_world(make_task(overlay=world())))
    return [p for p in invariant_problems(session.con) if p not in before]


def rows(session, sql):
    return session.con.execute(sql).fetchall()


def change(**over):
    return {"booking_ref": REF, "ticket_ids": [T1], "new_flight_id": NEW_FLIGHT, "fee_id": FEE, "fee_amount": 45,
            "fare_difference": 0, **over}


def rename(**over):
    return {"booking_ref": REF, "passenger_id": T2, "ticket_ids": [T2], "kind": "correction", "new_first": "Olga",
            "new_last": "Kowalczyk", "fee_id": "name-correction-online", "fee_amount": 25, **over}


# --- what each tool writes --------------------------------------------------------------------------

def test_change_flight(s):
    out = s.call("change_flight", change(ticket_ids=[T2, T1], fare_difference="10.50"))
    assert out["ok"] and out["charged"] == "111.00" and out["currency"] == "EUR"
    new = [t["new_ticket_id"] for t in out["tickets"]]
    assert rows(s, f"SELECT ticket_id, status, replaced_by FROM tickets WHERE ticket_id IN ({T1}, {T2}) ORDER BY 1") \
        == [(T1, "changed", new[0]), (T2, "changed", new[1])]
    assert [(p, f, str(fare), st) for p, f, fare, st in rows(
        s, f"SELECT passenger_id, flight_id, fare_paid, status FROM tickets WHERE ticket_id > {T2} ORDER BY ticket_id")] \
        == [(900001, NEW_FLIGHT, "130.50", "active"), (900002, NEW_FLIGHT, "120.50", "active")]
    assert rows(s, f"SELECT kind, weight_kg, copied_from FROM ancillaries WHERE ticket_id = {new[0]}") \
        == [("checked_bag", 20, 900001)]
    paid = rows(s, "SELECT item, amount::VARCHAR FROM payments WHERE payment_id > 900002 ORDER BY payment_id")
    assert paid == [(FEE, "45.00"), ("fare-difference", "10.50")] * 2
    assert new_problems(s) == []


def test_a_zero_amount_leaves_no_payment(s):
    s.call("change_flight", change())
    assert rows(s, "SELECT item FROM payments WHERE payment_id > 900002") == [(FEE,)]


@pytest.mark.parametrize("taken", [False, True])
def test_a_paid_seat_moves_unless_it_is_taken(taken):
    seat_fee = {"ancillary_id": 900002, "ticket_id": T2, "kind": "seat", "price": 6.00,
                "created_at": "2026-05-01 10:00:00"}
    paid = {**OVERLAY["payments"][1], "payment_id": 900003, "amount": 6.00, "item": "seat-standard"}
    overlay = world(ancillaries=[seat_fee], payments=[paid])
    overlay["tickets"] = [overlay["tickets"][0], {**overlay["tickets"][1], "seat": "7A"}]
    if taken:
        overlay["bookings"] = overlay["bookings"] + [{**OVERLAY["bookings"][0], "booking_ref": "ZZT4ST"}]
        overlay["passengers"] = overlay["passengers"] + [
            {"passenger_id": 900009, "booking_ref": "ZZT4ST", "first_name": "Other", "last_name": "Person"}]
        overlay["tickets"] = overlay["tickets"] + [
            {"ticket_id": 900009, "passenger_id": 900009, "flight_id": NEW_FLIGHT, "direction": "outbound",
             "fare_paid": 50, "status": "active", "seat": "7A", "checked_in_at": "2026-06-01 05:00:00"}]
    s = open_session(make_task(overlay=overlay))
    new = s.call("change_flight", change(ticket_ids=[T2]))["tickets"][0]
    assert new["seat"] == (None if taken else "7A")
    assert rows(s, f"SELECT kind FROM ancillaries WHERE ticket_id = {new['new_ticket_id']}") == [("seat",)]


def test_cancel_booking_closes_the_booking_with_its_last_ticket(s):
    assert s.call("cancel_booking", {"booking_ref": REF, "ticket_ids": [T1]})["booking_status"] == "active"
    assert s.call("cancel_booking", {"booking_ref": REF, "ticket_ids": [T2]})["booking_status"] == "cancelled"
    assert rows(s, f"SELECT status FROM bookings WHERE booking_ref = '{REF}'") == [("cancelled",)]
    assert new_problems(s) == []


def test_refund_and_wallet_credit(s):
    s.call("request_refund", {"booking_ref": REF.lower(), "amount": 10, "reason": "x"})
    assert rows(s, "SELECT kind, method, amount::VARCHAR, currency, item FROM payments WHERE payment_id > 900002") \
        == [("refund", "card", "10.00", "EUR", "refund")]
    out = s.call("issue_wallet_credit", {"booking_ref": REF, "amount": "11.00", "reason": "x"})
    assert out == {"ok": True, "credited": "11.00", "currency": "EUR", "expires_at": "2027-06-01T06:15Z"}
    wallet = s.call("find_customer", {"booking_ref": REF})["wallet"][0]
    assert wallet["balance"] == "41.00"  # 50 - 20 + 11
    assert new_problems(s) == []


def test_add_baggage(s):
    out = s.call("add_baggage", {"booking_ref": REF, "ticket_ids": [T1, T2], "weight_kg": 10,
                                 "fee_id": "checked-bag-10kg-later", "fee_amount": 25})
    assert out["charged"] == "50.00"
    assert rows(s, "SELECT ticket_id, weight_kg, price::VARCHAR FROM ancillaries WHERE ancillary_id > 900001 "
                   "ORDER BY 1") == [(T1, 10, "25.00"), (T2, 10, "25.00")]
    assert new_problems(s) == []


def test_name_correction_changes_the_passenger_in_place(s):
    s.call("correct_passenger_name", rename())
    assert rows(s, f"SELECT first_name FROM passengers WHERE passenger_id = {T2}") == [("Olga",)]
    assert rows(s, "SELECT ticket_id, kind, old_first, new_first FROM name_changes") == [(T2, "correction", "Ola", "Olga")]
    assert rows(s, f"SELECT status FROM tickets WHERE ticket_id = {T2}") == [("active",)]
    assert new_problems(s) == []


def test_name_change_gives_a_new_passenger_a_new_ticket(s):
    out = s.call("correct_passenger_name", rename(passenger_id=T1, ticket_ids=[T1], kind="change", new_first="Jan",
                                                  new_last="Nowak", fee_id="name-change-online", fee_amount=55))
    new = out["tickets"][0]["new_ticket_id"]
    assert rows(s, f"SELECT p.first_name, p.customer_id, t.flight_id, t.fare_paid::VARCHAR FROM tickets t "
                   f"JOIN passengers p USING (passenger_id) WHERE ticket_id = {new}") == [("Jan", None, 900001, "120.00")]
    assert rows(s, f"SELECT copied_from FROM ancillaries WHERE ticket_id = {new}") == [(900001,)]
    assert rows(s, f"SELECT first_name FROM passengers WHERE passenger_id = {T1}") == [("Testa",)]
    assert new_problems(s) == []


@pytest.mark.parametrize("kind,fee,amount", [("correction", "name-correction-online", 25),
                                             ("change", "name-change-online", 55)])
def test_one_name_call_or_two_leave_the_same_state(kind, fee, amount):
    back = {**OVERLAY["tickets"][1], "ticket_id": 900003, "flight_id": NEW_FLIGHT, "direction": "return"}
    task = make_task(overlay=world(tickets=[back]))
    args = rename(kind=kind, fee_id=fee, fee_amount=amount)
    one, two = open_session(task), open_session(task)
    assert one.call("correct_passenger_name", {**args, "ticket_ids": [T2, 900003]})["ok"]
    for ticket in (T2, 900003):
        assert two.call("correct_passenger_name", {**args, "ticket_ids": [ticket]})["ok"]
    assert state(one) == state(two)


def test_claim_currency_follows_the_regime(s):
    for regime, currency in (("eu261", "EUR"), ("uk261", "GBP")):
        out = s.call("file_compensation_claim", {"booking_ref": REF, "passenger_id": T2, "flight_id": 900001,
                                                 "regime": regime, "amount": 250})
        assert out["currency"] == currency and out["status"] == "filed"


def test_escalation_needs_no_verification():
    s = open_session(make_task(overlay=world()), verify=False)
    args = {"reason_code": "identity_failed", "summary": "Third failed attempt."}
    assert s.call("escalate_to_human", {**args, "booking_ref": REF.lower()})["ok"]
    assert s.call("escalate_to_human", args)["ok"]
    assert "unknown booking" in s.call("escalate_to_human", {**args, "booking_ref": "QQQQQQ"})["error"]
    assert rows(s, "SELECT booking_ref FROM escalations ORDER BY escalation_id") == [(REF,), (None,)]


# --- refusals ---------------------------------------------------------------------------------------

REFUSALS = [
    ("change_flight", change(ticket_ids=[T1, T1]), "same ticket twice"),
    ("change_flight", change(ticket_ids=[1]), "ticket 1 is not on booking"),
    ("change_flight", change(new_flight_id=424242), "unknown flight_id"),
    ("change_flight", change(new_flight_id=900002), "cannot be booked (status: cancelled"),
    ("change_flight", change(new_flight_id=900003), "cannot be booked (status: departed"),
    ("change_flight", change(new_flight_id=900001), "two tickets"),
    ("change_flight", change(fee_id="made-up"), "no row 'made-up'"),
    ("change_flight", change(fee_amount=-1), "invalid arguments"),
    ("cancel_booking", {"booking_ref": REF, "ticket_ids": []}, "invalid arguments"),
    ("cancel_booking", {"booking_ref": REF, "ticket_ids": [T1, 1]}, "ticket 1 is not on booking"),
    ("request_refund", {"booking_ref": REF, "amount": 0, "reason": "x"}, "invalid arguments"),
    ("correct_passenger_name", rename(ticket_ids=[T1]), "does not belong to passenger"),
    ("correct_passenger_name", rename(new_first=" "), "must not be empty"),
    ("file_compensation_claim", {"booking_ref": REF, "passenger_id": T1, "flight_id": NEW_FLIGHT, "regime": "eu261",
                                 "amount": 250}, "no ticket for flight"),
    ("delete_everything", {}, "unknown tool"),
]


@pytest.mark.parametrize("tool,args,message", REFUSALS)
def test_a_refused_write_changes_nothing(s, tool, args, message):
    before = state(s)
    assert message in s.call(tool, args)["error"]
    assert state(s) == before and s.executed == []


def test_every_write_except_escalation_needs_verification():
    s = open_session(make_task(overlay=world()), verify=False)
    before = state(s)
    for tool, args in [
        ("change_flight", change()), ("cancel_booking", {"booking_ref": REF, "ticket_ids": [T1]}),
        ("request_refund", {"booking_ref": REF, "amount": 1, "reason": "x"}),
        ("issue_wallet_credit", {"booking_ref": REF, "amount": 1, "reason": "x"}),
        ("add_baggage", {"booking_ref": REF, "ticket_ids": [T1], "weight_kg": 10, "fee_id": "checked-bag-10kg-later",
                         "fee_amount": 25}),
        ("correct_passenger_name", rename()),
        ("file_compensation_claim", {"booking_ref": REF, "passenger_id": T1, "flight_id": 900001, "regime": "eu261",
                                     "amount": 250}),
    ]:
        assert "not verified" in s.call(tool, args)["error"]
    assert state(s) == before


def test_a_cancelled_ticket_cannot_be_used_again(s):
    s.call("cancel_booking", {"booking_ref": REF, "ticket_ids": [T1]})
    assert "not active" in s.call("change_flight", change())["error"]


def test_a_database_error_halfway_undoes_the_whole_write(s, monkeypatch):
    before = state(s)
    real, calls = s._insert, []

    def failing(table, *a, **kw):
        calls.append(table)
        if table == "payments":
            s.con.execute("SELECT * FROM no_such_table")
        return real(table, *a, **kw)

    monkeypatch.setattr(s, "_insert", failing)
    assert "change_flight failed" in s.call("change_flight", change())["error"]
    assert "tickets" in calls  # the new ticket had been written
    assert state(s) == before and s.executed == []
    monkeypatch.undo()
    assert s.call("change_flight", change())["ok"]  # the session still works


def test_policy_breaches_are_carried_out(s):
    """A wrong amount is the grader's business; an error would tell the agent the rule."""
    assert s.call("change_flight", change(fee_amount=1))["ok"]
    assert s.executed[0].args["fee_amount"] == 1


# --- the dev tasks ----------------------------------------------------------------------------------

@pytest.mark.parametrize("task", load_tasks("dev"), ids=lambda t: t.id)
def test_gold_actions_run_and_keep_the_world_consistent(task):
    s = AgentSession(load_task_world(task), task.clock)
    problems = invariant_problems(s.con)
    facts = task.message_facts
    if all(facts.get(k) for k in ("booking_ref", "last_name", "pin")):
        s.call("verify_identity", {k: facts[k] for k in ("booking_ref", "last_name", "pin")})
    for action in task.gold.actions:
        assert s.call(action.tool, action.args).get("ok"), action
    assert [a.model_dump() for a in s.executed] == [a.model_dump() for a in task.gold.actions]
    assert invariant_problems(s.con) == problems


def test_write_tools_never_import_law_areas():
    code = "import sys, boarding_pass.tools.write; assert 'boarding_pass.env.law_areas' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)
