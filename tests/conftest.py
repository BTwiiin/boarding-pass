"""Shared invented test data: one overlay task on top of the base world. Everything here is made up."""

import pytest

from boarding_pass.tasks.schema import Task

PIN = "0473"
REF = "ZZT3ST"

OVERLAY = {
    "customers": [
        {"customer_id": 900001, "first_name": "Testa", "last_name": "Kowalczyk",
         "email": "testa.kowalczyk@example.com"},
    ],
    "flights": [
        {"flight_id": 900001, "flight_number": "{CARRIER_HU}9001", "company": "hu", "origin": "BUD",
         "destination": "FCO", "sched_dep": "2026-06-10 06:30:00", "sched_arr": "2026-06-10 08:10:00",
         "status": "scheduled", "current_fare": 89.99},
        {"flight_id": 900002, "flight_number": "{CARRIER_HU}9003", "company": "hu", "origin": "BUD",
         "destination": "FCO", "sched_dep": "2026-06-10 15:00:00", "sched_arr": "2026-06-10 16:40:00",
         "status": "cancelled", "cancellation_notice_at": "2026-05-30 09:00:00",
         "disruption_cause": "technical", "current_fare": 79.99},
        {"flight_id": 900003, "flight_number": "{CARRIER_HU}9005", "company": "hu", "origin": "BUD",
         "destination": "FCO", "sched_dep": "2026-06-01 05:30:00", "sched_arr": "2026-06-01 07:10:00",
         "status": "departed", "actual_dep": "2026-06-01 05:40:00", "current_fare": 69.99},
        {"flight_id": 900004, "flight_number": "{CARRIER_HU}9007", "company": "hu", "origin": "BUD",
         "destination": "FCO", "sched_dep": "2026-06-01 01:00:00", "sched_arr": "2026-06-01 02:40:00",
         "status": "arrived", "actual_dep": "2026-06-01 01:05:00", "actual_arr": "2026-06-01 02:41:00",
         "current_fare": 59.99},
    ],
    "bookings": [
        {"booking_ref": REF, "customer_id": 900001, "pin": PIN, "currency": "EUR", "status": "active",
         "created_at": "2026-05-01 10:00:00"},
    ],
    "passengers": [
        {"passenger_id": 900001, "booking_ref": REF, "customer_id": 900001, "first_name": "Testa",
         "last_name": "Kowalczyk"},
        {"passenger_id": 900002, "booking_ref": REF, "customer_id": None, "first_name": "Ola",
         "last_name": "Kowalczyk"},
    ],
    "tickets": [
        {"ticket_id": 900001, "passenger_id": 900001, "flight_id": 900001, "direction": "outbound",
         "fare_paid": 120.00, "status": "active"},
        {"ticket_id": 900002, "passenger_id": 900002, "flight_id": 900001, "direction": "outbound",
         "fare_paid": 110.00, "status": "active"},
    ],
    "ancillaries": [
        {"ancillary_id": 900001, "ticket_id": 900001, "kind": "checked_bag", "weight_kg": 20, "price": 30.00,
         "created_at": "2026-05-01 10:00:00"},
    ],
    "payments": [
        {"payment_id": 900001, "booking_ref": REF, "kind": "charge", "method": "card", "amount": 230.00,
         "currency": "EUR", "item": "fare", "created_at": "2026-05-01 10:00:00"},
        {"payment_id": 900002, "booking_ref": REF, "kind": "charge", "method": "card", "amount": 30.00,
         "currency": "EUR", "item": "checked-bag-20kg-booking", "created_at": "2026-05-01 10:00:00"},
    ],
    "wallet_transactions": [
        {"wallet_tx_id": 900001, "customer_id": 900001, "amount": 15.00, "currency": "EUR", "reason": "goodwill",
         "created_at": "2025-03-01 09:00:00", "expires_at": "2026-03-01 09:00:00"},
        {"wallet_tx_id": 900002, "customer_id": 900001, "amount": 50.00, "currency": "EUR", "reason": "goodwill",
         "created_at": "2026-01-01 09:00:00", "expires_at": "2027-01-01 09:00:00"},
        {"wallet_tx_id": 900003, "customer_id": 900001, "amount": -20.00, "currency": "EUR",
         "reason": "booking_payment", "booking_ref": REF, "created_at": "2026-05-01 10:00:00"},
    ],
    "verification_attempts": [
        {"attempt_id": 900001, "booking_ref": REF, "success": True, "attempted_at": "2026-05-20 08:00:00"},
        {"attempt_id": 900002, "booking_ref": REF, "success": False, "attempted_at": "2026-05-31 08:00:00"},
        {"attempt_id": 900003, "booking_ref": REF, "success": False, "attempted_at": "2026-05-31 08:05:00"},
    ],
}


def make_task(**changes) -> Task:
    data = {
        "id": "dev-0001", "split": "dev", "family": "flight-change", "template": "test-template",
        "clock": "2026-06-01T06:15Z",
        "message_facts": {"booking_ref": REF, "last_name": "Kowalczyk", "pin": PIN},
        "message": f"Booking {REF}, surname Kowalczyk, PIN {PIN}. Can I move my flight to another day?",
        "overlay": OVERLAY,
        "case_queries": [{"tool": "search_flights", "args": {"origin": "BUD", "destination": "FCO",
                                                              "date": "2026-06-10"}}],
        "gold": {"outcome": "act", "actions": [{"tool": "change_flight", "args": {
            "booking_ref": REF, "ticket_ids": [900001], "new_flight_id": 900001,
            "fee_id": "flight-change-online-early", "fee_amount": "45", "fare_difference": 0}}],
            "reply_must_include": ["45.00"], "rules": ["test-rule"]},
        "required_sections": [["fees#flight-change-online-early"]],
        "distractors": ["fees#flight-change-online-late"],
    }
    data.update(changes)
    return Task.model_validate(data)


@pytest.fixture
def task() -> Task:
    return make_task()
