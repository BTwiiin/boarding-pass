"""Fee sheet, ruleset, task files, case file and `tasks check`. Invented rules and tasks only."""

import json
from decimal import Decimal

import pytest
import yaml
from pydantic import ValidationError

from boarding_pass.cli import main
from boarding_pass.tasks import ruleset
from boarding_pass.tasks.casefile import NOT_ATTEMPTED, build_case_file, render_case_file
from boarding_pass.tasks.check import check_tasks
from boarding_pass.tasks.feesheet import FeeSheetError, fee_amount, fees, parse_fees
from boarding_pass.tasks.ruleset import RulesetError, cite, load_facts, load_rules, rule, trace
from boarding_pass.tasks.store import dump_task, overlay_sql, read_task, save_task
from boarding_pass.env.world import load_world
from conftest import OVERLAY, PIN, REF, make_task

# --- fee sheet --------------------------------------------------------------------------------------


def test_fee_sheet_rows_and_amounts():
    rows = fees()
    assert len(rows) == 38
    assert fee_amount("checked-bag-20kg-booking", "EUR") == Decimal("30.00")
    assert fee_amount("checked-bag-20kg-booking", "GBP") == Decimal("26.00")
    assert fee_amount("flight-change-online-early", "GBP") == Decimal("39.00")
    deadline = rows["deadline-cancel-online"]
    assert deadline.eur is None and deadline.gbp is None and deadline.when == "3 hours before scheduled departure"
    with pytest.raises(ValueError):
        fee_amount("deadline-cancel-online", "EUR")
    with pytest.raises(KeyError):
        fee_amount("no-such-fee", "EUR")


TABLE = "| id | item | channel | when | EUR (Hungary, Malta) | GBP (UK) | notes |\n|---|---|---|---|---|---|---|\n"


def test_fee_sheet_fails_on_duplicate_id_and_bad_amount(tmp_path):
    dup = tmp_path / "dup.md"
    dup.write_text(TABLE + "| a | A | Online | x | 1.00 | 1.00 | |\n| a | A | Online | x | 2.00 | 2.00 | |\n")
    with pytest.raises(FeeSheetError, match="duplicate"):
        parse_fees(dup)
    bad = tmp_path / "bad.md"
    bad.write_text(TABLE + "| a | A | Online | x | ten | 1.00 | |\n")
    with pytest.raises(FeeSheetError, match="not a number"):
        parse_fees(bad)


# --- ruleset ----------------------------------------------------------------------------------------


@pytest.fixture
def empty_registry(monkeypatch):
    monkeypatch.setattr(ruleset, "_RULES", {})


def test_trace_records_rules_and_static_and_dynamic_cites(empty_registry):
    @rule("test-fee-by-days", cites=["doc#static-a", ["doc#alt-1", "doc#alt-2"]])
    def fee_by_days(days: int) -> str:
        if days >= 3:
            cite("doc#early")
            return "early"
        cite("doc#late", "doc#late-alt")
        return "late"

    @rule("test-outer")
    def outer(days: int) -> str:
        return fee_by_days(days) + fee_by_days(days)  # called twice: recorded once

    with trace() as tr:
        assert outer(1) == "latelate"
    assert tr.rules == ["test-outer", "test-fee-by-days"]
    assert tr.required_sections == [["doc#static-a"], ["doc#alt-1", "doc#alt-2"], ["doc#late", "doc#late-alt"]]
    assert fee_by_days(5) == "early"  # outside a trace: no recording, no error


def test_duplicate_rule_id_and_cite_outside_a_rule(empty_registry):
    rule("test-dup")(lambda: None)
    with pytest.raises(RulesetError, match="duplicate"):
        rule("test-dup")(lambda: None)
    with pytest.raises(RuntimeError):
        cite("doc#x")


def test_load_rules_imports_each_file_once(empty_registry, tmp_path):
    (tmp_path / "invented.py").write_text(
        "from boarding_pass.tasks.ruleset import rule\n\n@rule('test-invented', cites=['doc#a'])\n"
        "def invented():\n    return 1\n")
    assert "test-invented" in load_rules(tmp_path)
    assert "test-invented" in load_rules(tmp_path)  # second call: no duplicate error


def test_facts_need_a_cite(tmp_path):
    ok = tmp_path / "ok.yaml"
    ok.write_text("eu:\n  short:\n    amount: 1\n    cite: law#art1\n  list: [{value: 2, cite: [a#1, a#2]}]\n")
    facts = load_facts(ok)
    assert ruleset.fact_cites(facts) == ["law#art1", "a#1", "a#2"]
    bad = tmp_path / "bad.yaml"
    bad.write_text("eu:\n  short:\n    amount: 1\n  long: [{value: 2, cite: ''}]\n")
    with pytest.raises(RulesetError) as err:
        load_facts(bad)
    assert any("eu.short" in p and "no cite" in p for p in err.value.problems)
    assert any("eu.long[0]" in p for p in err.value.problems)


def test_check_cites():
    if not ruleset.SECTIONS_PATH.exists():
        pytest.skip("corpus not built")
    assert ruleset.check_cites(["fees#flight-change-online-early", "fees#no-such-row"]) == ["fees#no-such-row"]


# --- task files and overlay -------------------------------------------------------------------------


def test_overlay_sql_round_trip():
    overlay = {"customers": [{"customer_id": 900009, "first_name": "Seán", "last_name": "O'Brien",
                              "email": "sean.obrien@example.org"}],
               "bookings": [{"booking_ref": "ZZ9999", "customer_id": 900009, "pin": "0012", "currency": "EUR",
                             "status": "active", "created_at": "2026-05-02 08:00:00"}]}
    con = load_world(overlay_sql(overlay))
    assert con.execute("SELECT first_name, last_name FROM customers WHERE customer_id = 900009").fetchone() == (
        "Seán", "O'Brien")
    assert con.execute("SELECT pin FROM bookings WHERE booking_ref = 'ZZ9999'").fetchone() == ("0012",)
    with pytest.raises(ValueError):
        overlay_sql({"customers": [{"customer_id": 1, "drop table x": 1}]})


def test_task_save_and_read_round_trip(tmp_path, task):
    path = save_task(task, tmp_path)
    assert path == tmp_path / "dev" / "dev-0001.yaml"
    again = read_task(path)
    assert again == task and dump_task(again) == path.read_text()
    assert yaml.safe_load(path.read_text())["clock"] == "2026-06-01T06:15Z"


def test_task_schema_rejects_bad_fields():
    with pytest.raises(ValidationError):
        make_task(id="test-0001")  # split is dev
    with pytest.raises(ValidationError):
        make_task(message_facts={"pin": 473})  # a PIN must be quoted text
    with pytest.raises(ValidationError):
        make_task(overlay={"tickets": [{"ticket_id": 900001, "colour": "red"}]})
    with pytest.raises(ValidationError):
        make_task(case_queries=[{"tool": "change_flight", "args": {}}])  # not a read tool


# --- case file --------------------------------------------------------------------------------------


def test_case_file_order_and_content(task):
    entries = build_case_file(task)
    assert [e["tool"] for e in entries] == [
        "get_current_date", "verify_identity", "get_booking", "find_customer",
        "get_flight_status", "get_distance", "search_flights"]  # one flight on the booking; no repeats
    assert entries[1]["result"] == {"verified": True, "failed_attempts": 0}
    assert entries[-1]["args"] == {"origin": "BUD", "destination": "FCO", "date": "2026-06-10"}
    assert PIN not in json.dumps(entries[2:])
    assert json.loads(render_case_file(task)) == entries


def test_case_file_without_verification_details(task):
    entries = build_case_file(make_task(message_facts={"booking_ref": REF}))
    assert entries[1] == {"verify_identity": NOT_ATTEMPTED}
    assert [e.get("tool") for e in entries[2:]] == ["search_flights"]


# --- tasks check ------------------------------------------------------------------------------------


def _write(root, folder, task, name=None):
    path = root / folder / f"{name or task.id}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_task(task))
    return path


def test_tasks_check_good_and_broken(tmp_path, capsys):
    corpus = ruleset.SECTIONS_PATH.exists()
    good = make_task() if corpus else make_task(required_sections=[], distractors=[])
    _write(tmp_path, "dev", good)
    assert check_tasks(tmp_path) == []

    _write(tmp_path, "dev", make_task(id="dev-0002", required_sections=[], distractors=[]), name="dev-9999")
    _write(tmp_path, "train", make_task(id="dev-0003", required_sections=[], distractors=[]))
    _write(tmp_path, "dev", make_task(id="dev-0004", family="subscription", required_sections=[],
                                      distractors=[], message=""))
    low_id = json.loads(json.dumps(OVERLAY))
    low_id["customers"][0]["customer_id"] = 5
    _write(tmp_path, "dev", make_task(id="dev-0005", overlay=low_id, message="", required_sections=[],
                                      distractors=[]))
    missing = make_task(id="dev-0006", message="", required_sections=[["fees#no-such-row"]], distractors=[])
    missing.gold.actions[0].args["ticket_ids"] = [999999]
    _write(tmp_path, "dev", missing)
    _write(tmp_path, "test", make_task(id="test-0001", split="test", required_sections=[], distractors=[]))
    (tmp_path / "dev" / "dev-0007.yaml").write_text("id: dev-0007\nsplit: dev\n")

    failures = check_tasks(tmp_path)
    text = "\n".join(failures)
    assert "dev-9999.yaml: file name does not match id dev-0002" in text
    assert "train/dev-0003.yaml: split is dev but the file is not in dev/" in text
    assert "family subscription is held out" in text
    assert "customer_id must be an integer >= 900001, got 5" in text
    assert "ticket_id 999999 does not exist" in text
    assert ("unknown section ID fees#no-such-row" in text) if corpus else ("corpus not built" in text)
    assert "dev-0007.yaml: family: Field required" in text
    assert "near-duplicate messages across splits" in text  # test-0001 repeats the dev messages
    assert "booking_ref ZZT3ST" not in text  # overlay booking refs are new, not base-world ones

    assert main(["tasks", "check", "--root", str(tmp_path)]) == 1
    assert capsys.readouterr().out.rstrip().endswith("Result: FAIL")


def test_tasks_check_passes_on_an_empty_folder(tmp_path, capsys):
    assert main(["tasks", "check", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == "Result: PASS"


def test_tasks_show(tmp_path, capsys, task):
    save_task(task, tmp_path)
    assert main(["tasks", "show", "dev-0001", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "id: dev-0001" in out and '"tool": "search_flights"' in out


# --- clock consistency and messages -----------------------------------------------------------------

def test_base_world_is_consistent_only_inside_the_clock_window():
    from datetime import datetime
    from boarding_pass.tasks.check import clock_problems
    con = load_world()
    assert clock_problems(con, datetime(2026, 5, 31, 23, 56)) == []
    assert clock_problems(con, datetime(2026, 6, 1, 6, 39)) == []
    assert any("created_at after the clock" in p for p in clock_problems(con, datetime(2026, 5, 31, 23, 50)))
    assert any("departing at or before the clock" in p for p in clock_problems(con, datetime(2026, 6, 1, 6, 40)))


def test_overlay_events_after_the_clock_are_caught():
    from boarding_pass.tasks.check import clock_problems
    from boarding_pass.tasks.store import load_task_world
    late = make_task(clock="2026-06-01T01:00Z")  # the overlay's departed flight left at 05:40
    problems = clock_problems(load_task_world(late), late.clock)
    assert any("flights.actual_dep after the clock" in p for p in problems)


def test_message_rules():
    from boarding_pass.tasks.check import message_problems
    assert message_problems(make_task()) == []
    assert message_problems(make_task(message="")) == []  # not yet worded
    missing = message_problems(make_task(message=f"Booking {REF}, PIN {PIN}: please move my flight."))
    assert missing == ["message does not state message_facts.last_name ('Kowalczyk')"]
    leaky = make_task(message=f"{REF} Kowalczyk {PIN}: is it 45 EUR, the flight-change-online-early fee "
                              f"(fees#flight-change-online-late)?")
    problems = message_problems(leaky)
    assert "message contains the gold amount 45" in problems
    assert "message contains the fee id flight-change-online-early" in problems
    assert "message contains the section ID fees#flight-change-online-late" in problems
    # an amount inside another number is not a leak
    assert message_problems(make_task(message=f"{REF} Kowalczyk {PIN} flight 9450 at 4.50 pm, 145 km")) == []


def test_plans_folder_is_not_scanned_as_tasks(tmp_path, task):
    from boarding_pass.tasks.store import task_files
    save_task(task, tmp_path)
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "dev.yaml").write_text("[]\n")
    assert [p.name for p in task_files(tmp_path)] == ["dev-0001.yaml"]


def test_committed_tasks_pass_the_check():
    if not ruleset.SECTIONS_PATH.exists():
        pytest.skip("corpus not built")
    assert check_tasks() == []
