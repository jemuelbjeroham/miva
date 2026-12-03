"""T1 correlation rules: policies/correlation_rules.yaml, validated on load (an unknown fact or suspect is refused,
so a typo never silently turns a rule off). Data, never code."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from miva_contracts import FaultDomain
from pydantic import BaseModel, ConfigDict, Field, field_validator

FACTS = frozenset({
    "link_lost", "input_lost", "input_silent", "input_ok", "component_fault", "chain_healthy", "output_alarm",
    "output_symptoms_any", "probe_offline",
})  # fmt: skip
Suspect = Literal["link", "source", "first_faulty_component", "probe", "last_component"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Then(_Strict):
    fault_domain: FaultDomain
    suspect: Suspect
    confidence: float = Field(ge=0.0, le=1.0)


class CorrelationRule(_Strict):
    id: str
    when: dict[str, bool | list[str]]
    then: Then

    @field_validator("when")
    @classmethod
    def _known(cls, v: dict) -> dict:
        unknown = sorted(set(v) - FACTS)
        if unknown:
            raise ValueError(f"unknown facts {unknown} (known: {sorted(FACTS)})")
        return v

    def holds(self, facts: dict[str, bool], symptoms: set[str]) -> bool:
        for k, want in self.when.items():
            if isinstance(want, list):
                if not symptoms & set(want):
                    return False
            elif facts.get(k, False) != want:
                return False
        return True


class Thresholds(_Strict):
    lipsync_ms: float = 45.0
    cc_errors: int = 1
    loudness_lufs: float = -16.0


class CorrelationRules(_Strict):
    version: int
    confident_at: float = Field(0.7, ge=0.0, le=1.0)
    conflict_margin: float = 0.15
    change_lookback_h: float = 6.0
    change_boost: float = 0.05
    symptom_thresholds: Thresholds = Thresholds()
    rules: list[CorrelationRule] = Field(min_length=1)

    @classmethod
    def load(cls, path: Path) -> CorrelationRules:
        return cls.model_validate(yaml.safe_load(Path(path).read_text()))
