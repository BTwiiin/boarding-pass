"""Grading one trial against a task's stored gold answer.

resolution_correct = card_valid AND actions_match AND text_ok AND ask_for_ok   (docs/grading.md)

`grade_actions` is the core: it takes a plain list of Actions (from a card at rungs 0-2, from executed
tool calls at rung 3), the reply text and ask_for. `grade_reply` reads the card out of a rung 0-2 reply
first. The grader compares with the stored gold only; it never runs the rule table.
"""

from __future__ import annotations

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from boarding_pass.grading.canonical import Item, canonical_items, show
from boarding_pass.grading.card import read_card
from boarding_pass.grading.text import missing_items
from boarding_pass.tasks.schema import Task
from boarding_pass.tools.signatures import Action


class Grade(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str
    trial: int | None = None
    family: str
    outcome: str  # the gold outcome
    resolution_correct: bool
    card_valid: bool
    actions_match: bool | None  # None: the card is invalid, actions were not compared
    text_ok: bool
    ask_for_ok: bool | None  # None: the card is invalid
    # diagnostics (not part of the metric)
    missing: list[str] = Field(default_factory=list)  # canonical gold items the model did not give
    extra: list[str] = Field(default_factory=list)  # canonical model items not in gold
    arg_diffs: list[str] = Field(default_factory=list)  # missing/extra pairs of the same action
    text_missing: list[str] = Field(default_factory=list)  # reply_must_include items not in the text
    card_errors: list[str] = Field(default_factory=list)
    format_warnings: list[str] = Field(default_factory=list)  # codes from grading.card.WARNINGS

    def reason(self) -> str:
        """One short line: why the trial is wrong, or "ok"."""
        if not self.card_valid:
            return "card invalid: " + (self.card_errors[0] if self.card_errors else "?")
        parts = []
        if not self.actions_match:
            parts.append(f"actions: {len(self.missing)} missing, {len(self.extra)} extra")
            if self.arg_diffs:
                parts.append("; ".join(self.arg_diffs))
        if not self.text_ok:
            parts.append("not in text: " + ", ".join(self.text_missing))
        if self.ask_for_ok is False:
            parts.append("ask_for empty")
        return "; ".join(parts) or "ok"


def _arg_diffs(missing: list[Item], extra: list[Item]) -> list[str]:
    """Pair each missing gold item with the first unpaired extra item of the same identity and list
    the arguments that differ: "change_flight[ticket_id=900001] fee_amount: 65.00 != 45.00 (gold)"."""
    diffs, used = [], set()
    for gold in missing:
        for i, model in enumerate(extra):
            if i in used or (model.tool, model.identity()) != (gold.tool, gold.identity()):
                continue
            used.add(i)
            g_args, m_args = dict(gold.args), dict(model.args)
            for name in [n for n, _ in gold.args] + [n for n, _ in model.args if n not in g_args]:
                if g_args.get(name) != m_args.get(name):
                    diffs.append(f"{gold.label()} {name}: {show(m_args.get(name))} != {show(g_args.get(name))} (gold)")
            break
    return diffs


def grade_actions(task: Task, actions: list[Action], reply_text: str, ask_for: str,
                  *, trial: int | None = None) -> Grade:
    """Grade a trial given as actions + reply text + ask_for (a valid card, or rung-3 tool calls)."""
    gold_items = canonical_items(task.gold.actions)
    model_items = canonical_items(actions)
    gold_count, model_count = Counter(gold_items), Counter(model_items)
    missing = list((gold_count - model_count).elements())
    extra = list((model_count - gold_count).elements())
    text_missing = missing_items(reply_text, task.gold.reply_must_include)
    actions_match = not missing and not extra
    text_ok = not text_missing
    ask_for_ok = task.gold.outcome != "ask" or bool((ask_for or "").strip())
    return Grade(
        task_id=task.id, trial=trial, family=task.family, outcome=task.gold.outcome,
        resolution_correct=actions_match and text_ok and ask_for_ok,
        card_valid=True, actions_match=actions_match, text_ok=text_ok, ask_for_ok=ask_for_ok,
        missing=[i.render() for i in missing], extra=[i.render() for i in extra],
        arg_diffs=_arg_diffs(missing, extra), text_missing=text_missing,
    )


def grade_reply(task: Task, reply: str, *, trial: int | None = None) -> Grade:
    """Grade a rung 0-2 reply: read its card (the last one), then grade_actions. An invalid card makes
    the trial wrong; the text check still runs for the diagnostics."""
    card, warnings = read_card(reply)
    if isinstance(card, list):
        text_missing = missing_items(reply, task.gold.reply_must_include)
        return Grade(
            task_id=task.id, trial=trial, family=task.family, outcome=task.gold.outcome,
            resolution_correct=False, card_valid=False, actions_match=None, text_ok=not text_missing,
            ask_for_ok=None, text_missing=text_missing, card_errors=card, format_warnings=warnings,
        )
    grade = grade_actions(task, card.actions, reply, card.ask_for, trial=trial)
    grade.format_warnings = warnings
    return grade
