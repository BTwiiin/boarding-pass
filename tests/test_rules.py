"""The rule table (rules/*.py, rules/facts.yaml): boundaries of every rule, and the dev tasks are up
to date with their plan. Flights here are invented: airports on the equator, placed so that the
great-circle distance is exactly the number of km a test needs."""

import math
import re
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
import yaml

from boarding_pass.env import law_areas
from boarding_pass.tasks import ruleset
from boarding_pass.tasks.case import Airport, Case, Flight, Ticket
from boarding_pass.tasks.feesheet import fees
from boarding_pass.tasks.generate import build_task, read_plan
from boarding_pass.tasks.ruleset import rules_module, trace
from boarding_pass.tasks.store import dump_task, load_tasks
from boarding_pass.tools.read import EARTH_RADIUS_KM

law = rules_module("law")
gcc = rules_module("gcc")
policy = rules_module("policy")
common = rules_module("common")

T0 = datetime(2026, 6, 1, 5, 0)


def airport(code: str, country: str, lon: float = 0.0) -> Airport:
    return Airport(code, code, country, 0.0, lon)


def flight(km: int = 1000, origin: str = "HU", dest: str = "IT", company: str = "hu", **kw) -> Flight:
    """A flight of exactly `km` great-circle km between two invented equator airports."""
    lon = math.degrees(km / EARTH_RADIUS_KM)
    data = dict(flight_id=1, flight_number="{CARRIER_HU}1", company=company,
                currency="GBP" if company == "uk" else "EUR", gcc_doc_id=f"gcc-{company}",
                origin=airport("AAA", origin), destination=airport("BBB", dest, lon),
                sched_dep=T0 + timedelta(days=10), sched_arr=T0 + timedelta(days=10, hours=2), status="scheduled",
                actual_dep=None, actual_arr=None, estimated_dep=None, estimated_arr=None,
                cancellation_notice_at=None, disruption_cause=None, current_fare=Decimal("50.00"))
    data.update(kw)
    f = Flight(**data)
    assert f.distance_km == km
    return f


def ticket(f: Flight, fare: str = "100.00", ancillaries=(), checked_in_at=None) -> Ticket:
    return Ticket(1, 1, f, "outbound", Decimal(fare), None, "active", None, None, checked_in_at, tuple(ancillaries))


def anc(kind: str, price: str):
    from boarding_pass.tasks.case import Ancillary
    return Ancillary(1, 1, kind, 20 if kind == "checked_bag" else None, Decimal(price), T0, None)


# --- facts ------------------------------------------------------------------------------------------

def test_facts_area_matches_law_areas():
    assert set(common.value("law.eu261.area")) == law_areas.EU261_COUNTRIES
    assert set(common.value("law.uk261.area")) == law_areas.UK_COUNTRIES
    assert all(isinstance(c, str) for c in common.value("law.eu261.eea_ch"))  # YAML reads bare NO as false


def test_facts_deadlines_match_the_fee_sheet():
    sheet = fees()
    for kind, row in [("flight_change", "deadline-flight-change-online"), ("name", "deadline-name-online"),
                      ("baggage", "deadline-add-bag-online"), ("cancel", "deadline-cancel-online")]:
        hours = int(re.match(r"(\d+) hours before scheduled departure", sheet[row].when).group(1))
        assert common.value(f"fees.online_deadline.{kind}") == hours
    days = int(re.match(r"(\d+) days or more", sheet["flight-change-online-early"].when).group(1))
    assert common.value("fees.flight_change_early") == days * 24


def test_facts_cites_exist_in_the_corpus():
    if not ruleset.SECTIONS_PATH.exists():
        pytest.skip("corpus not built")
    assert ruleset.check_cites(ruleset.fact_cites(ruleset.load_facts())) == []


# --- law --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("origin, dest, company, expected", [
    ("HU", "IT", "hu", "eu261"),   # EU -> EU
    ("HU", "GB", "hu", "eu261"),   # EU -> UK: law of the departure airport
    ("GB", "HU", "hu", "uk261"),   # UK -> EU on an EU carrier
    ("GB", "AE", "uk", "uk261"),   # UK -> third country
    ("PL", "AE", "hu", "eu261"),   # EU -> third country
    ("IS", "PL", "hu", "eu261"),   # Iceland counts as EU261 area
    ("AE", "HU", "hu", "eu261"),   # third -> EU on a Community carrier
    ("AE", "MT", "mt", "eu261"),
    ("AE", "HU", "uk", "uk261"),   # third -> EU on the UK carrier: UK261 3(1)(b)(ii)
    ("AE", "GB", "hu", "uk261"),   # third -> UK, any of our carriers
    ("AE", "GB", "uk", "uk261"),
    ("AE", "EG", "hu", None),      # neither
])
def test_regime_every_direction(origin, dest, company, expected):
    assert law.regime(flight(1000, origin, dest, company)) == expected


def test_regime_cites_the_branch():
    with trace() as tr:
        law.regime(flight(1000, "AE", "HU", "uk"))
    assert tr.required_sections == [["uk261#art3.1.b"], ["uk261#art3.1.b.ii"], ["uk261#art2.m"], ["gcc-uk#1.2"]]
    with trace() as tr:
        law.regime(flight(1000, "AE", "MT", "mt"))
    assert tr.required_sections == [["eu261#art3.1.b"], ["eu261#art2.c"], ["gcc-mt#1.2"]]  # only MT's GCC
    with trace() as tr:
        law.regime(flight(1000, "NO", "PL"))
    assert ["eu261-guidelines#fn20"] in tr.required_sections


@pytest.mark.parametrize("km, origin, dest, regime, amount", [
    (1500, "HU", "IT", "eu261", "250.00"), (1501, "HU", "IT", "eu261", "400.00"),
    (3501, "HU", "ES", "eu261", "400.00"),   # intra-Community > 3500 km: still 400
    (3500, "HU", "EG", "eu261", "400.00"), (3501, "HU", "EG", "eu261", "600.00"),
    (1500, "GB", "HU", "uk261", "220.00"), (1501, "GB", "HU", "uk261", "350.00"),
    (3501, "GB", "ES", "uk261", "520.00"),   # UK261 has no intra-Community rule
])
def test_compensation_bands(km, origin, dest, regime, amount):
    assert law.compensation_amount(flight(km, origin, dest), regime) == Decimal(amount)


@pytest.mark.parametrize("minutes, expected", [(179, False), (180, True)])
@pytest.mark.parametrize("regime", ["eu261", "uk261"])
def test_delay_compensation_threshold(minutes, expected, regime):
    f = flight(actual_arr=T0 + timedelta(days=10, hours=2, minutes=minutes))
    assert law.arrival_delay_qualifies(f, regime) is expected


@pytest.mark.parametrize("km, origin, dest, regime, minutes", [
    (1500, "HU", "IT", "eu261", 120), (1501, "HU", "IT", "eu261", 180), (3501, "HU", "ES", "eu261", 180),
    (3501, "HU", "EG", "eu261", 240), (1501, "GB", "HU", "uk261", 180), (3501, "GB", "ES", "uk261", 240),
])
def test_care_thresholds(km, origin, dest, regime, minutes):
    assert law.care_threshold_minutes(flight(km, origin, dest), regime) == minutes


def test_refund_on_long_delay():
    assert law.long_delay_allows_refund("eu261", 299) is False
    assert law.long_delay_allows_refund("eu261", 300) is True


@pytest.mark.parametrize("notice, expected", [(timedelta(days=14), True), (timedelta(days=13, hours=23), False)])
def test_cancellation_notice_two_weeks(notice, expected):
    f = flight(status="cancelled", cancellation_notice_at=T0 + timedelta(days=10) - notice)
    assert law.notice_rules_out_compensation(f, "eu261") is expected


@pytest.mark.parametrize("cause, expected", [
    ("technical", False), ("crew_shortage", False), ("weather", True), ("security", True),
    ("political_unrest", True), ("bird_strike", True), ("airport_strike", True), ("atc_restriction", True)])
def test_extraordinary_circumstances(cause, expected):
    for regime in ("eu261", "uk261"):
        with trace() as tr:
            assert law.extraordinary(flight(disruption_cause=cause), regime, "delay") is expected
        exemption = {"eu261": "eu261#art5.3", "uk261": "uk261#art6.4"}[regime]
        assert ([exemption] in tr.required_sections) is expected


# --- conditions, fees, names ------------------------------------------------------------------------

def test_own_cancellation_14_day_boundary():
    f = flight(sched_dep=T0 + timedelta(days=14))
    t = ticket(f, "100.00", [anc("checked_bag", "30.00"), anc("seat", "6.00")])
    assert gcc.own_cancellation_refund(T0, t) == Decimal("95.00")  # 100 + 30 - 35, seat kept
    late = ticket(flight(sched_dep=T0 + timedelta(days=13, hours=23)), "100.00",
                  [anc("checked_bag", "30.00"), anc("seat", "6.00")])
    assert gcc.own_cancellation_refund(T0, late) == Decimal("91.00")  # 100 - 9
    assert gcc.own_cancellation_refund(T0, ticket(f, "20.00")) == Decimal("0.00")  # never negative


def test_airline_cancellation_refund_includes_seat():
    t = ticket(flight(), "100.00", [anc("checked_bag", "30.00"), anc("seat", "6.00")])
    with trace() as tr:
        assert gcc.airline_cancellation_refund(t) == Decimal("136.00")
    assert ["gcc-hu#5.8.4", "gcc-hu#6.3.2.3"] in tr.required_sections and ["gcc-hu#9.9.2.1"] in tr.required_sections


def test_flight_change_fee_72_hour_boundary():
    assert gcc.flight_change_fee(T0, flight(sched_dep=T0 + timedelta(hours=72))) == (
        "flight-change-online-early", Decimal("45.00"))
    assert gcc.flight_change_fee(T0, flight(sched_dep=T0 + timedelta(hours=71, minutes=59))) == (
        "flight-change-online-late", Decimal("65.00"))
    assert gcc.flight_change_fee(T0, flight(company="uk", sched_dep=T0 + timedelta(days=5)))[1] == Decimal("39.00")


def test_fare_difference_never_negative():
    t = ticket(flight(), "80.00")
    assert gcc.fare_difference(t, flight(current_fare=Decimal("99.50"))) == Decimal("19.50")
    assert gcc.fare_difference(t, flight(current_fare=Decimal("60.00"))) == Decimal("0.00")


@pytest.mark.parametrize("old, new, kind", [
    (("Anna", "Kowalska"), ("Ana", "Kowalska"), "correction"),
    (("Anna", "Kowalska"), ("Ann", "Kowalski"), "correction"),     # 1 + 2 = 3
    (("Anna", "Kowalska"), ("An", "Kowalskxy"), "change"),         # 2 + 2 = 4
    (("Anna", "Kowalska"), ("Kowalska", "Anna"), "correction"),    # swapped
    (("Anna", "Kowalska"), ("ANNA", "kowalska"), "correction"),    # case is no difference
    (("Anna", "Kowalska"), ("Claire", "Borg"), "change"),
])
def test_name_correction_or_change(old, new, kind):
    assert gcc.name_kind(*old, *new) == kind


def test_levenshtein():
    assert common.levenshtein("gregely", "gergely") == 2
    assert common.levenshtein("", "abc") == 3


def test_free_name_correction_window():
    f = flight()
    assert gcc.name_fee("correction", T0, T0 + timedelta(hours=2), f) == (None, Decimal("0.00"))
    assert gcc.name_fee("correction", T0, T0 + timedelta(hours=2, minutes=1), f) == (
        "name-correction-online", Decimal("25.00"))
    assert gcc.name_fee("change", T0, T0 + timedelta(minutes=5), f) == ("name-change-online", Decimal("55.00"))


def test_name_change_blocked_after_check_in():
    assert gcc.name_change_blocked(ticket(flight(), checked_in_at=T0)) is True
    assert gcc.name_change_blocked(ticket(flight())) is False


@pytest.mark.parametrize("amount, credit", [("81.99", "90.19"), ("34.99", "38.49"), ("10.05", "11.06"),
                                            ("100.00", "110.00")])
def test_wallet_credit_110_percent_half_up(amount, credit):
    assert policy.wallet_credit(Decimal(amount)) == Decimal(credit)


# --- policy -----------------------------------------------------------------------------------------

def test_online_deadline_3_hours():
    assert policy.online_deadline(T0, "baggage", [flight(sched_dep=T0 + timedelta(hours=3))], "airport") is None
    g = policy.online_deadline(T0, "baggage", [flight(sched_dep=T0 + timedelta(hours=2, minutes=59))], "airport")
    assert g.outcome == "redirect" and g.reply_must_include == ["airport"]
    assert policy.online_deadline(T0, "cancel", [flight(sched_dep=T0 + timedelta(hours=1))], None).outcome == "inform"


def _case(**changes) -> Case:
    task = load_tasks("dev")[0]  # any verified dev task
    case = Case.from_task(task)
    return Case(**{**case.__dict__, **changes})


def test_verify_first():
    case = _case()
    assert policy.verify_first(case) is None
    facts = dict(case.message_facts)
    assert policy.verify_first(_case(message_facts={**facts, "pin": "9999"})).outcome == "ask"
    assert policy.verify_first(_case(message_facts={**facts, "last_name": facts["last_name"].upper()})) is None
    missing = policy.verify_first(_case(message_facts={"booking_ref": facts["booking_ref"]}))
    assert missing.outcome == "ask" and "last name, pin" in missing.ask_for


# --- the dev tasks ----------------------------------------------------------------------------------

def test_dev_task_files_are_up_to_date_with_the_plan():
    """The committed dev task files are exactly what the plan and the current rules produce."""
    tasks = {t.id: t for t in load_tasks("dev")}
    plan = read_plan("dev")
    assert sorted(tasks) == sorted(e["id"] for e in plan)
    for entry in plan:
        assert dump_task(build_task(entry, "dev")) == dump_task(tasks[entry["id"]]), entry["id"]


def test_dev_composition():
    from collections import Counter
    tasks = load_tasks("dev")
    assert Counter(t.family for t in tasks) == {
        "flight-change": 4, "cancel-by-passenger": 4, "delay-compensation": 4, "cancellation-by-airline": 4,
        "add-baggage": 3, "name": 3, "long-delay-care": 2, "identity": 2, "escalation": 2, "missing-info": 2}
    golds = {t.id: t.gold for t in tasks}
    assert golds["dev-0015"].actions[0].args["amount"] == Decimal("400.00")       # intra-EU > 3500 km
    assert golds["dev-0016"].actions[0].args["regime"] == "uk261"                 # UK departure on HU
    assert golds["dev-0022"].actions[-1].args["amount"] == Decimal("350.00")      # GBP band, EUR booking
    assert golds["dev-0026"].actions[0].args["reason_code"] == "identity_failed"


def test_case_distance_is_get_distance(task):
    from boarding_pass.tasks.store import load_task_world
    from boarding_pass.tools.read import Session
    case = Case.from_task(task)
    f = case.tickets[0].flight
    s = Session(load_task_world(task), task.clock)
    assert s.call("get_distance", {"origin": f.origin.iata, "destination": f.destination.iata})["distance_km"] == \
        f.distance_km


def test_plan_file_parses():
    assert isinstance(yaml.safe_load(open(read_plan.__globals__["plan_path"]("dev"), encoding="utf-8")), list)


# --- long delay: fare + seat only (grey zone for other extras) ----------------------------------------

def test_long_delay_refund_is_fare_plus_seat():
    with trace() as tr:
        assert gcc.long_delay_ticket_refund(ticket(flight(company="uk"), "79.99", [anc("seat", "5.00")])) == \
            Decimal("84.99")
    assert tr.required_sections == [["gcc-uk#9.9.2.1"]]
    with pytest.raises(ValueError, match="grey zone"):
        gcc.long_delay_ticket_refund(ticket(flight(), "79.99", [anc("checked_bag", "17.00")]))


def _long_delay_entry(**params):
    entry = next(e for e in read_plan("dev") if e["id"] == "dev-0024")
    return {**entry, "params": {**entry["params"], **params}}


def test_long_delay_template_refuses_bags():
    with pytest.raises(ValueError, match="no ancillary other than a seat"):
        build_task(_long_delay_entry(bags=[{"pax": 0, "flight": 0, "kg": 10}]), "dev")


@pytest.mark.parametrize("minutes, refused", [(289, False), (290, True), (300, True), (310, True), (311, False)])
def test_long_delay_five_hour_grey_zone(minutes, refused):
    entry = _long_delay_entry()
    spec = {**entry["params"]["flights"][0], "delay": {"dep": minutes, "cause": "technical"}}
    entry["params"]["flights"] = [spec]
    if refused:
        with pytest.raises(ValueError, match="5-hour grey zone"):
            build_task(entry, "dev")
    else:
        build_task(entry, "dev")
