"""The case file: what the model is shown at rungs 0-2 instead of calling tools itself.

build_case_file() runs, on a fresh task world, the read calls a competent agent would make, using
the read tools themselves (the same code as rung 3). It is built at run time, never stored.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from boarding_pass.tasks.schema import Task
from boarding_pass.tasks.store import load_task_world
from boarding_pass.tools.read import Session

NOT_ATTEMPTED = "not attempted: the customer gave no complete verification details"


def _jsonable(args: dict[str, Any]) -> dict[str, Any]:
    return {k: v.isoformat() if isinstance(v, date) else v for k, v in args.items()}


def build_case_file(task: Task) -> list[dict[str, Any]]:
    session = Session(load_task_world(task), task.clock)
    entries: list[dict[str, Any]] = []
    done: set[str] = set()

    def run(tool: str, args: dict[str, Any] | None = None) -> dict:
        args = _jsonable(args or {})
        key = json.dumps([tool, args], sort_keys=True)
        result = session.call(tool, args)
        if key not in done:  # the same call twice adds nothing
            done.add(key)
            entries.append({"tool": tool, "args": args, "result": result})
        return result

    run("get_current_date")
    facts = task.message_facts
    if all(facts.get(k) for k in ("booking_ref", "last_name", "pin")):
        verified = run("verify_identity", {"booking_ref": facts["booking_ref"], "last_name": facts["last_name"],
                                           "pin": facts["pin"]}).get("verified", False)
    else:
        entries.append({"verify_identity": NOT_ATTEMPTED})
        verified = False
    if verified:
        booking = run("get_booking", {"booking_ref": facts["booking_ref"]})
        run("find_customer", {"booking_ref": facts["booking_ref"]})
        for t in booking.get("tickets", []):
            run("get_flight_status", {"flight_number": t["flight_number"], "date": t["sched_dep"][:10]})
            run("get_distance", {"origin": t["origin"], "destination": t["destination"]})
    for q in task.case_queries:
        run(q.tool, q.args)
    return entries


def render_case_file(task: Task) -> str:
    return json.dumps(build_case_file(task), indent=2, ensure_ascii=False)
