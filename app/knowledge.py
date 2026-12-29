"""Validated offline dictionary. Literal terms are compiled once at startup."""

import re
import tomllib
from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Category = Literal[
    "unknown", "database", "network", "capacity", "application", "authentication"
]
Severity = Literal["unknown", "low", "medium", "high", "critical"]


def phrases(words: list[str]) -> re.Pattern:
    # Match whole terms, longest first. Empty sets can never match.
    alternatives = "|".join(
        re.escape(word) for word in sorted(words, key=len, reverse=True)
    )
    return re.compile(
        r"(?<!\w)(?:" + alternatives + r")(?!\w)" if alternatives else r"(?!)", re.I
    )


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    category: Category
    title: str = Field(min_length=1, max_length=80)
    weight: int = Field(ge=1, le=10)
    terms: list[str] = Field(min_length=1)
    primary: list[str] = []
    high_impact: bool = False
    primary_title: str = Field(default="", max_length=80)
    primary_summary: str = Field(default="", max_length=100)
    diagnostic: list[str] = []
    diagnostic_note: str = Field(default="", max_length=200)
    suffixes: list[str] = []
    requires: list[str] = []
    exclude: list[str] = []
    support: list[str] = []
    recovery: list[str] = []
    consequences: list[str] = []
    consequence_note: str = Field(default="", max_length=160)
    actions: list[str] = []
    action_label: str = Field(default="", max_length=64)
    metric: Literal[
        "", "pool_pct", "disk_pct", "memory_pct", "queue_depth", "cpu_pct"
    ] = ""
    observation: str = Field(min_length=1, max_length=200)
    check: str = Field(min_length=1, max_length=500)
    missing: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def valid(self):
        if self.category == "unknown":
            raise ValueError("unknown is reserved for abstention")
        for words in (
            self.terms,
            self.primary,
            self.diagnostic,
            self.suffixes,
            self.requires,
            self.exclude,
            self.support,
            self.recovery,
            self.actions,
            self.consequences,
        ):
            if any(not w or len(w) > 120 for w in words) or len(
                set(w.casefold() for w in words)
            ) != len(words):
                raise ValueError("Use unique nonempty terms up to 120 characters")
        if not (bool(self.actions) == bool(self.action_label) == bool(self.metric)):
            raise ValueError("Actions require a label and a measurement")
        if bool(self.consequences) != bool(self.consequence_note):
            raise ValueError("Consequences need an explanation")
        if not set(self.primary).issubset(self.terms):
            raise ValueError("Primary terms must be a subset of terms")
        if bool(self.diagnostic) != bool(self.diagnostic_note):
            raise ValueError("Diagnostic terms and note must be configured together")
        if not self.primary and (self.primary_title or self.primary_summary):
            raise ValueError("A primary description requires primary terms")
        return self

    @cached_property
    def matchers(self):
        return {
            name: phrases(getattr(self, name))
            for name in (
                "terms",
                "primary",
                "requires",
                "exclude",
                "support",
                "diagnostic",
                "recovery",
                "actions",
                "consequences",
            )
        }

    def match(self, clause: str) -> str | None:
        matches = self.matchers
        if matches["exclude"].search(clause) or (
            self.requires and not matches["requires"].search(clause)
        ):
            return None
        if found := matches["primary"].search(clause) or matches["terms"].search(
            clause
        ):
            return found[0].lower()
        for suffix in self.suffixes:
            if re.search(r"(?i)\w" + re.escape(suffix) + r"\b", clause):
                return "*" + suffix
        return None


class Dictionary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(pattern=r"^6\.\d+\.\d+$")
    rules: dict[str, Rule] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_keys(self):
        for key in self.rules:
            if not re.fullmatch("[a-z][a-z0-9_]{0,47}", key):
                raise ValueError("Invalid rule identifier")
        return self


KB = Dictionary.model_validate(
    tomllib.loads(Path(__file__).with_name("knowledge.toml").read_text(encoding="utf8"))
)
