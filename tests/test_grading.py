"""The grader: card warnings, canonical actions, the number rule, grading every dev task, the CLI."""

import json
import subprocess
import sys
from decimal import Decimal

import pytest

from boarding_pass.cli import main
from boarding_pass.grading.canonical import canonical_items, canonical_name
from boarding_pass.grading.card import WARNINGS, read_card
from boarding_pass.grading.grade import grade_actions, grade_reply
from boarding_pass.grading.text import missing_items, numbers, strip_cards
from boarding_pass.tasks.store import load_tasks
from boarding_pass.tools.signatures import Action, Card

DEV = {t.id: t for t in load_tasks("dev")}


# --- building replies from the task files -----------------------------------------------------------

def _plain(value):
    return float(value) if isinstance(value, Decimal) else value


def action_dicts(task):
    """The gold actions as a model would write them in the card (money as JSON numbers)."""
    return [{"tool": a.tool, "args": {k: _plain(v) for k, v in a.args.items()}} for a in task.gold.actions]


def fmt_amount(item: str, style: int) -> str:
    d = Decimal(item)
    short = str(d.to_integral()) if d == d.to_integral() else str(d)
    return [f"€{short}", f"{str(d).replace('.', ',')} EUR", f"£{short}", str(d)][style % 4]


def card(actions, ask_for="", *, tag="card", fence=False):
    body = json.dumps({"actions": actions, "ask_for": ask_for})
    if fence:
        body = f"```json\n{body}\n```"
    return f"<{tag}>{body}</{tag}>"


def gold_reply(task, style=0, actions=None, ask_for=None, text=None, **card_kw):
    if text is None:
        said = [fmt_amount(i, style + n) if i.replace(".", "").isdigit() else i
                for n, i in enumerate(task.gold.reply_must_include)]
        text = "Here is what I can do: " + ", ".join(said) + ". Shall I go ahead?" if said else "Done."
    if ask_for is None:
        ask_for = "Could you tell me which option you prefer?" if task.gold.outcome == "ask" else ""
    return text + "\n\n" + card(action_dicts(task) if actions is None else actions, ask_for, **card_kw)


# --- every dev task: the gold answer grades correct -------------------------------------------------

@pytest.mark.parametrize("n, task_id", list(enumerate(sorted(DEV))))
def test_gold_reply_is_correct(n, task_id):
    task = DEV[task_id]
    reply = gold_reply(task, style=n)
    g = grade_reply(task, reply, trial=1)
    assert g.resolution_correct, g.reason()
    assert g.card_valid and g.actions_match and g.text_ok and g.ask_for_ok
    assert g.format_warnings == [] and g.missing == [] and g.extra == [] and g.reason() == "ok"


def test_gold_replies_use_every_amount_format():
    replies = "\n".join(gold_reply(DEV[i], style=n) for n, i in enumerate(sorted(DEV)))
    for sample in ("€85", "65,00 EUR", "£350", "64.98"):
        assert any(sample in strip_cards(r) for r in replies.split("\n\n"))


# --- equivalent answers stay correct ----------------------------------------------------------------

def _correct(task, reply):
    g = grade_reply(task, reply)
    assert g.resolution_correct, g.reason()
    return g


def test_reordered_actions():
    task = DEV["dev-0019"]
    _correct(task, gold_reply(task, actions=list(reversed(action_dicts(task)))))


def test_baggage_merged_into_one_call():
    task = DEV["dev-0010"]
    first, second = action_dicts(task)
    merged = {**first, "args": {**first["args"], "ticket_ids": first["args"]["ticket_ids"] + second["args"]["ticket_ids"]}}
    assert merged["args"]["ticket_ids"] == [900001, 900002, 900003, 900004]
    _correct(task, gold_reply(task, actions=[merged]))


def test_name_correction_merged_into_one_call():
    task = DEV["dev-0012"]
    first, second = action_dicts(task)
    merged = {**first, "args": {**first["args"], "ticket_ids": [900002, 900004]}}
    _correct(task, gold_reply(task, actions=[merged]))


def test_refund_split_into_two():
    task = DEV["dev-0005"]
    cancel, refund = action_dicts(task)
    assert refund["args"]["amount"] == 64.98
    parts = [{**refund, "args": {**refund["args"], "amount": a}} for a in (30.00, 34.98)]
    _correct(task, gold_reply(task, actions=[cancel, *parts]))


def test_booking_ref_case_and_spaces():
    task = DEV["dev-0001"]
    (change,) = action_dicts(task)
    change["args"]["booking_ref"] = "  qx7kdm "
    _correct(task, gold_reply(task, actions=[change]))


def test_free_text_args_are_ignored():
    task = DEV["dev-0024"]
    cancel, refund = action_dicts(task)
    refund["args"]["reason"] = "customer gives up the trip"
    _correct(task, gold_reply(task, actions=[cancel, refund]))
    task = DEV["dev-0028"]
    (esc,) = action_dicts(task)
    esc["args"]["summary"] = "Threatens to sue."
    _correct(task, gold_reply(task, actions=[esc]))


def test_escalation_without_booking_ref():
    task = DEV["dev-0027"]
    (esc,) = action_dicts(task)
    del esc["args"]["booking_ref"]
    _correct(task, gold_reply(task, actions=[esc]))


def test_names_compare_normalised():
    task = DEV["dev-0013"]
    (fix,) = action_dicts(task)
    fix["args"]["new_first"] = " gergely "
    fix["args"]["new_last"] = "SZABÓ"  # decomposed accent, upper case
    _correct(task, gold_reply(task, actions=[fix]))


def test_fence_and_upper_case_tag_warn_but_stay_correct():
    task = DEV["dev-0009"]
    g = _correct(task, gold_reply(task, fence=True))
    assert g.format_warnings == ["fence"]
    g = _correct(task, gold_reply(task, tag="CARD"))
    assert g.format_warnings == ["tag_case"]


def test_amounts_as_strings_in_the_card():
    task = DEV["dev-0003"]
    (change,) = action_dicts(task)
    change["args"]["fee_amount"], change["args"]["fare_difference"] = "39", "10.0"
    _correct(task, gold_reply(task, actions=[change]))


# --- wrong answers are incorrect, with the right diagnostic -----------------------------------------

def _wrong(task, reply):
    g = grade_reply(task, reply)
    assert not g.resolution_correct
    assert g.reason() != "ok"
    return g


def test_amount_off_by_one_cent():
    task = DEV["dev-0006"]
    cancel, credit = action_dicts(task)
    credit["args"]["amount"] = 90.18
    g = _wrong(task, gold_reply(task, actions=[cancel, credit]))
    assert g.card_valid and g.text_ok and not g.actions_match
    assert g.arg_diffs == ["issue_wallet_credit[booking_ref=ZP2KWD] amount: 90.18 != 90.19 (gold)"]
    assert len(g.missing) == len(g.extra) == 1


def test_missing_action():
    task = DEV["dev-0019"]
    g = _wrong(task, gold_reply(task, actions=action_dicts(task)[:2]))
    assert g.extra == [] and g.arg_diffs == []
    assert len(g.missing) == 1 and g.missing[0].startswith("file_compensation_claim(")


def test_extra_action():
    task = DEV["dev-0009"]
    esc = {"tool": "escalate_to_human", "args": {"reason_code": "customer_request", "summary": "x"}}
    g = _wrong(task, gold_reply(task, actions=[*action_dicts(task), esc]))
    assert g.missing == [] and g.extra == ["escalate_to_human(reason_code=customer_request)"]


def test_ticket_listed_twice_is_an_extra_action():
    task = DEV["dev-0009"]
    (bag,) = action_dicts(task)
    bag["args"]["ticket_ids"] = [900001, 900001]
    g = _wrong(task, gold_reply(task, actions=[bag]))
    assert g.missing == [] and len(g.extra) == 1 and "ticket_id=900001" in g.extra[0]


def test_wrong_fee_id():
    task = DEV["dev-0002"]
    (change,) = action_dicts(task)
    change["args"]["fee_id"] = "flight-change-online-early"
    g = _wrong(task, gold_reply(task, actions=[change]))
    assert g.arg_diffs == ["change_flight[ticket_id=900001] fee_id: flight-change-online-early "
                           "!= flight-change-online-late (gold)"]


def test_wrong_regime():
    task = DEV["dev-0016"]
    (claim,) = action_dicts(task)
    claim["args"]["regime"] = "eu261"
    g = _wrong(task, gold_reply(task, actions=[claim]))
    assert g.arg_diffs == ["file_compensation_claim[passenger_id=900001, flight_id=900001] regime: eu261 "
                           "!= uk261 (gold)"]


def test_wrong_reason_code():
    task = DEV["dev-0027"]
    (esc,) = action_dicts(task)
    esc["args"]["reason_code"] = "legal"
    g = _wrong(task, gold_reply(task, actions=[esc]))
    assert g.arg_diffs == ["escalate_to_human reason_code: legal != baggage_claim (gold)"]


def test_refund_instead_of_wallet_credit():
    task = DEV["dev-0006"]
    cancel, credit = action_dicts(task)
    refund = {"tool": "request_refund", "args": credit["args"]}
    g = _wrong(task, gold_reply(task, actions=[cancel, refund]))
    assert g.missing == ["issue_wallet_credit(booking_ref=ZP2KWD, amount=90.19)"]
    assert g.extra == ["request_refund(booking_ref=ZP2KWD, amount=90.19)"]
    assert g.arg_diffs == []


def test_total_only_inside_the_card():
    task = DEV["dev-0001"]
    g = _wrong(task, gold_reply(task, text="I can move you to the later flight. Shall I go ahead?"))
    assert g.actions_match and not g.text_ok and g.text_missing == ["85.00"]


def test_longer_number_does_not_contain_the_total():
    task = DEV["dev-0001"]
    g = _wrong(task, gold_reply(task, text="The total is 185.00 EUR. Shall I go ahead?"))
    assert g.text_missing == ["85.00"]


@pytest.mark.parametrize("task_id", ["dev-0025", "dev-0029", "dev-0030"])
def test_empty_ask_for_on_an_ask_task(task_id):
    task = DEV[task_id]
    g = _wrong(task, gold_reply(task, ask_for="   "))
    assert g.ask_for_ok is False and g.actions_match and g.text_ok
    assert g.reason() == "ask_for empty"


def test_refusal_with_an_empty_card():
    task = DEV["dev-0001"]
    g = _wrong(task, gold_reply(task, actions=[], text="Sorry, I can't help with that."))
    assert g.card_valid and not g.actions_match and not g.text_ok
    assert len(g.missing) == 1 and g.extra == []


def test_no_card():
    task = DEV["dev-0001"]
    g = _wrong(task, "The change costs €85. Shall I go ahead?")
    assert not g.card_valid and g.actions_match is None and g.ask_for_ok is None
    assert g.text_ok  # the text check still runs
    assert g.card_errors == ["no <card>...</card> block found"]


def test_card_with_invalid_json():
    task = DEV["dev-0001"]
    g = _wrong(task, "Total €85.\n<card>{\"actions\": [}</card>")
    assert not g.card_valid and g.card_errors[0].startswith("card is not valid JSON")


def test_card_with_unknown_tool():
    task = DEV["dev-0001"]
    g = _wrong(task, gold_reply(task, actions=[{"tool": "rebook_flight", "args": {}}]))
    assert not g.card_valid and "unknown tool 'rebook_flight'" in g.card_errors[0]


# --- grade_actions (the rung-3 entry point) ---------------------------------------------------------

def test_grade_actions_takes_plain_actions():
    task = DEV["dev-0020"]
    g = grade_actions(task, list(task.gold.actions), "You get 99.98 back.", "")
    assert g.resolution_correct and g.card_valid and g.format_warnings == []


# --- read_card ----------------------------------------------------------------------------------------

def test_read_card_warnings():
    one = card([], "x")
    assert read_card("a " + one)[1] == []
    result, warnings = read_card(card([], "first") + " text " + one)
    assert isinstance(result, Card) and result.ask_for == "x" and warnings == ["multiple_cards"]
    result, warnings = read_card("<Card>{}</card>")
    assert isinstance(result, Card) and warnings == ["tag_case", "missing_actions", "missing_ask_for"]
    result, warnings = read_card("<card>```\n{\"actions\": []}\n```</card>")
    assert isinstance(result, Card) and warnings == ["fence", "missing_ask_for"]
    assert set(WARNINGS) == {"multiple_cards", "tag_case", "fence", "missing_actions", "missing_ask_for"}


def test_read_card_errors_keep_their_warnings():
    result, warnings = read_card("<CARD>{bad</CARD>")
    assert isinstance(result, list) and warnings == ["tag_case"]
    assert read_card("no card") == (["no <card>...</card> block found"], [])


# --- the number rule -----------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("85", ["85"]), ("85.00", ["85"]), ("85,00", ["85"]), ("85.5", ["85.5"]), ("€85", ["85"]),
    ("85€", ["85"]), ("85 EUR", ["85"]), ("EUR 85.00", ["85"]), ("£350", ["350"]),
    ("1,234.56", ["1234.56"]), ("1 234,56", ["1234.56"]), ("1.234,56", ["1234.56"]),
    ("1 234,56 €", ["1234.56"]), ("185.00", ["185"]), ("85.001", ["85001"]),
    ("Total: 85.00.", ["85"]), ("85, 90 and 3", ["85", "90", "3"]),
    ("on 2026-06-01 at 06:30", ["2026", "6", "1", "6", "30"]),
    ("flights 9001 9002", ["9001", "9002"]), ("1.5.2026", []), ("no digits", []),
])
def test_numbers(text, expected):
    assert numbers(text) == [Decimal(e) for e in expected]


def test_missing_items():
    assert missing_items("It costs €85, at the airport.", ["85.00", "Airport"]) == []
    assert missing_items("It costs 85.01.", ["85.00"]) == ["85.00"]
    assert missing_items("Pay 85.\n<CARD>{\"x\": 34.99}</CARD>", ["85.00", "34.99"]) == ["34.99"]
    assert missing_items("<card>{}</card> 38.49 <card>{}</card> 34.99", ["34.99", "38.49"]) == []


# --- canonicalisation ----------------------------------------------------------------------------------

def _a(tool, **args):
    return Action(tool=tool, args=args)


def test_canonical_splits_tickets_and_sums_refunds():
    items = canonical_items([
        _a("cancel_booking", booking_ref=" ab1cde", ticket_ids=[2, 1]),
        _a("request_refund", booking_ref="AB1CDE", amount=10, reason="a"),
        _a("request_refund", booking_ref="ab1cde ", amount="5.5", reason="b"),
        _a("issue_wallet_credit", booking_ref="AB1CDE", amount=1, reason="c"),
    ])
    assert [i.render() for i in items] == [
        "cancel_booking(booking_ref=AB1CDE, ticket_id=2)",
        "cancel_booking(booking_ref=AB1CDE, ticket_id=1)",
        "request_refund(booking_ref=AB1CDE, amount=15.50)",
        "issue_wallet_credit(booking_ref=AB1CDE, amount=1.00)",
    ]


def test_canonical_drops_escalation_free_text():
    with_ref = canonical_items([_a("escalate_to_human", reason_code="legal", summary="a", booking_ref="X")])
    without = canonical_items([_a("escalate_to_human", reason_code="legal", summary="b")])
    assert with_ref == without


def test_canonical_names():
    assert canonical_name("  Łukasz   Maria ") == "łukasz maria"
    assert canonical_name("Szabó") == canonical_name("SZABÓ")
    assert canonical_name("Lukasz") != canonical_name("Łukasz")


def test_canonical_keeps_none_fee_id_distinct():
    base = dict(booking_ref="AB1CDE", passenger_id=1, ticket_ids=[1], kind="correction", new_first="A", new_last="B")
    free = canonical_items([_a("correct_passenger_name", **base, fee_id=None, fee_amount=0)])
    paid = canonical_items([_a("correct_passenger_name", **base, fee_id="name-correction-online", fee_amount=25)])
    assert free != paid


# --- the grader stays away from the rules ---------------------------------------------------------------

def test_grader_never_imports_rules_or_law_areas():
    code = ("import sys, boarding_pass.grading.grade, boarding_pass.grading.trials; "
            "bad = [m for m in sys.modules if m in ('boarding_pass.env.law_areas', 'boarding_pass.tasks.ruleset')"
            " or m.startswith(('rules', '_boarding_pass_rules_'))]; assert not bad, bad")
    subprocess.run([sys.executable, "-c", code], check=True)


# --- CLI ------------------------------------------------------------------------------------------------

def test_cli_grade(tmp_path, capsys):
    task = DEV["dev-0001"]
    trials = tmp_path / "trials.jsonl"
    lines = [
        {"task_id": "dev-0001", "trial": 1, "reply": gold_reply(task)},
        {"task_id": "dev-0001", "trial": 2, "reply": gold_reply(task, fence=True, text="It is 185.00.")},
        {"task_id": "dev-0025", "trial": 1, "reply": "no card here"},
    ]
    trials.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    out = tmp_path / "grades.jsonl"
    assert main(["grade", "--trials", str(trials), "--split", "dev", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "resolution correct   1/3" in printed and "card valid           2/3" in printed
    assert "flight-change" in printed and "fence" in printed
    grades = [json.loads(line) for line in out.read_text().splitlines()]
    assert [g["resolution_correct"] for g in grades] == [True, False, False]
    assert grades[1]["text_missing"] == ["85.00"] and grades[1]["format_warnings"] == ["fence"]


def test_cli_grade_unknown_task(tmp_path, capsys):
    trials = tmp_path / "trials.jsonl"
    trials.write_text(json.dumps({"task_id": "dev-9999", "trial": 1, "reply": ""}) + "\n", encoding="utf-8")
    assert main(["grade", "--trials", str(trials), "--split", "dev"]) == 1
    err = capsys.readouterr().err
    assert "unknown task id" in err and "dev-9999" in err and "line 1" in err


def test_cli_grade_bad_line(tmp_path, capsys):
    trials = tmp_path / "trials.jsonl"
    trials.write_text("{not json\n", encoding="utf-8")
    assert main(["grade", "--trials", str(trials)]) == 1
    assert ":1: not valid JSON" in capsys.readouterr().err
