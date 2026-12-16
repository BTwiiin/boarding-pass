"""The task file format: one YAML file per task, data/tasks/<split>/<id>.yaml."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer, field_validator, model_validator

from boarding_pass.env.layout import TABLES
from boarding_pass.tools.signatures import READ_TOOLS, Action, describe_errors

Split = Literal["dev", "test", "train"]
Family = Literal[
    "flight-change", "cancel-by-passenger", "add-baggage", "name", "delay-compensation",
    "cancellation-by-airline", "long-delay-care", "identity", "escalation", "missing-info",
    "channel-redirect", "subscription",
]
HELD_OUT_FAMILIES = frozenset({"channel-redirect", "subscription"})  # test split only
Outcome = Literal["act", "ask", "redirect", "escalate", "inform"]
TASK_ID_RE = re.compile(r"^(dev|test|train)-\d{4}$")
OVERLAY_MIN_ID = 900001  # overlay rows use IDs from here upward, so they never collide with the base


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadCall(Strict):
    """A read-tool call the case file includes; args are validated against READ_TOOLS[tool]."""
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_call(self) -> ReadCall:
        model = READ_TOOLS.get(self.tool)
        if model is None:
            raise ValueError(f"unknown read tool '{self.tool}' (read tools: {', '.join(READ_TOOLS)})")
        try:
            self.args = model.model_validate(self.args).model_dump()
        except ValidationError as err:
            raise ValueError(f"{self.tool}: " + "; ".join(describe_errors(err))) from None
        return self


class Gold(Strict):
    outcome: Outcome
    actions: list[Action] = Field(default_factory=list)  # validated against WRITE_TOOLS
    ask_for: str = ""  # free-text note for the human reviewer
    reply_must_include: list[str] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)


class Task(Strict):
    id: str
    split: Split
    family: Family
    template: str
    params: dict[str, Any] = Field(default_factory=dict)
    clock: datetime  # naive UTC
    message_facts: dict[str, str] = Field(default_factory=dict)  # values are text (a PIN keeps its 0)
    message: str = ""
    followup: str | None = None  # rung 3 only
    overlay: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    case_queries: list[ReadCall] = Field(default_factory=list)
    gold: Gold
    required_sections: list[list[str]] = Field(default_factory=list)
    distractors: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _id_format(cls, v: str) -> str:
        if not TASK_ID_RE.match(v):
            raise ValueError("id must look like dev-0007 / test-0007 / train-0007")
        return v

    @field_validator("clock")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return v.astimezone(UTC).replace(tzinfo=None) if v.tzinfo else v

    @field_validator("required_sections")
    @classmethod
    def _non_empty_requirements(cls, v: list[list[str]]) -> list[list[str]]:
        if any(not req for req in v):
            raise ValueError("every requirement lists at least one section ID")
        return v

    @field_validator("overlay")
    @classmethod
    def _known_tables_and_columns(cls, v: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
        for table, rows in v.items():
            if table not in TABLES:
                raise ValueError(f"unknown table {table!r}")
            for i, row in enumerate(rows):
                unknown = sorted(set(row) - set(TABLES[table]))
                if unknown:
                    raise ValueError(f"{table}[{i}]: unknown column(s) {', '.join(unknown)}")
        return v

    @model_validator(mode="after")
    def _id_matches_split(self) -> Task:
        if not self.id.startswith(self.split + "-"):
            raise ValueError(f"id {self.id} does not start with its split '{self.split}-'")
        return self

    @field_serializer("clock")
    def _dump_clock(self, v: datetime) -> str:
        return v.strftime("%Y-%m-%dT%H:%M:%SZ" if v.second else "%Y-%m-%dT%H:%MZ")
