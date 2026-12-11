"""Call forms: a form a call cue's voice fills while the caller talks (e.g. an issue report). Generic: the fields live
in the cue's local rule (policies/call_cues.local.yaml, gitignored), never in this code.

The model only proposes values (fill_report); code decides what each value means, whether it is valid and what is
still missing, and tells the model exactly that, so it asks only for those. submit_report is refused until every
required field is filled, and every "ask once" field has been answered ("not known" counts).

Field kinds:
- text      free text
- numbers   one or more whole numbers ("3, 5 and 7"), optionally within min..max
- choice    one of `options`; `aliases` map other words to an option ("east" -> "X")
- yes_no    yes / no
"""

from __future__ import annotations

import re
from typing import Literal

from miva_contracts.call_audio import ReportResult
from miva_contracts.console import PhoneReport, PhoneReportField
from pydantic import BaseModel, Field

UNKNOWN = "not known"
_UNKNOWN_WORDS = {"unknown", "not known", "not sure", "don't know", "dont know", "no idea", "n/a", "na"}
_YES = {"yes", "y", "true", "yeah", "yep"}
_NO = {"no", "n", "false", "nope"}


class FormField(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9_]+$", max_length=40)
    label: str = Field(max_length=80)
    kind: Literal["text", "numbers", "choice", "yes_no"] = "text"
    required: bool = False
    ask_once: bool = False  # optional, but ask for it once; "not known" is a fine answer
    min: int | None = None
    max: int | None = None
    options: list[str] = []
    aliases: dict[str, str] = {}
    hint: str | None = None  # for the voice: how to ask, what counts


class FormSpec(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9_]+$", max_length=40)
    title: str = Field(max_length=80)
    fields: list[FormField]


def _numbers(raw: str, f: FormField) -> tuple[list[int] | None, str | None]:
    nums = [int(n) for n in re.findall(r"\d+", raw)]
    if not nums:
        return None, "no number in it"
    bad = [n for n in nums if (f.min is not None and n < f.min) or (f.max is not None and n > f.max)]
    if bad:
        rng = f"{f.min if f.min is not None else ''}-{f.max if f.max is not None else ''}"
        return None, f"{', '.join(map(str, bad))} is outside {rng}"
    return sorted(set(nums)), None


def _choice(raw: str, f: FormField) -> tuple[str | None, str | None]:
    words = re.findall(r"[a-z0-9]+", raw.lower())
    found = set()
    for w in words:
        for opt in f.options:
            if w == opt.lower():
                found.add(opt)
        if w in {k.lower() for k in f.aliases}:
            found.add(next(v for k, v in f.aliases.items() if k.lower() == w))
    if len(found) == 1:
        return found.pop(), None
    if len(found) > 1:
        return None, f"both {' and '.join(sorted(found))}: which one?"
    return None, f"not one of {', '.join(f.options)}"


def _yes_no(raw: str) -> tuple[str | None, str | None]:
    first = (re.findall(r"[a-z]+", raw.lower()) or [""])[0]
    if first in _YES:
        return "yes", None
    if first in _NO:
        return "no", None
    return None, "needs a clear yes or no"


class FormState:
    """One call's form as it fills."""

    def __init__(self, spec: FormSpec) -> None:
        self.spec = spec
        self.values: dict[str, str] = {}
        self.unclear: dict[str, str] = {}
        self.submitted = False

    def field(self, fid: str) -> FormField | None:
        return next((f for f in self.spec.fields if f.id == fid), None)

    def fill(self, entries: list[tuple[str, str]]) -> list[str]:
        """Apply the model's proposals. Returns the field ids it named that this form does not have. A change after
        submitting makes the form unsubmitted again (the caller must confirm it again)."""
        before = (dict(self.values), dict(self.unclear))
        unknown = []
        for fid, raw in entries:
            f = self.field(fid)
            if f is None:
                unknown.append(fid)
                continue
            raw = (raw or "").strip()
            if not raw:
                continue
            if raw.lower() in _UNKNOWN_WORDS and not f.required:
                self.values[f.id], _ = UNKNOWN, self.unclear.pop(f.id, None)
                continue
            value, why = self._parse(f, raw)
            if why is None and value is not None:
                self.values[f.id] = value
                self.unclear.pop(f.id, None)
            else:
                self.unclear[f.id] = f'"{raw[:60]}": {why}'
        if (self.values, self.unclear) != before:
            self.submitted = False
        return unknown

    def _parse(self, f: FormField, raw: str) -> tuple[str | None, str | None]:
        if f.kind == "numbers":
            nums, why = _numbers(raw, f)
            return (", ".join(map(str, nums)) if nums else None), why
        if f.kind == "choice":
            return _choice(raw, f)
        if f.kind == "yes_no":
            return _yes_no(raw)
        return raw[:1000], None

    def missing(self) -> list[FormField]:
        """What the voice must still ask, in the form's order (required first come as written)."""
        return [f for f in self.spec.fields if (f.required or f.ask_once) and f.id not in self.values]

    def complete(self) -> bool:
        return not self.missing() and not [k for k in self.unclear if (f := self.field(k)) and f.required]

    def status(self, unknown: list[str] | None = None) -> ReportResult:
        """What the voice is told after each fill: exactly what to ask next."""
        done = self.complete()
        return ReportResult(
            ok=True,
            complete=done,
            submitted=self.submitted,
            ask_next=[f.label + ("" if f.required else " (optional: 'not known' is fine)") for f in self.missing()],
            unclear={(f.label if (f := self.field(k)) else k): why for k, why in self.unclear.items()},
            not_in_form=unknown or [],
            next=(
                "Read the whole form back to the caller; once they confirm it, call submit_report."
                if done and not self.submitted
                else None
            ),  # fmt: skip
        )

    def submit(self) -> ReportResult:
        if not self.complete():
            return self.status().model_copy(update={"ok": False, "error": "not complete: ask for ask_next first"})
        self.submitted = True
        return self.status().model_copy(update={"detail": "saved and shown on the console"})

    def view(self) -> PhoneReport:
        return PhoneReport(
            form=self.spec.id,
            title=self.spec.title,
            submitted=self.submitted,
            fields=[
                PhoneReportField(
                    id=f.id,
                    label=f.label,
                    value=self.values.get(f.id),
                    required=f.required,
                    unclear=self.unclear.get(f.id),
                )
                for f in self.spec.fields
            ],
        )


def form_instructions(spec: FormSpec) -> str:
    """The form, as the voice's instructions list it (built in code from the local rule)."""
    lines = [
        f"THE FORM: {spec.title} (only when the caller's purpose needs it, as your prompt says; fill it with "
        "fill_report; field ids in brackets)"
    ]
    for f in spec.fields:
        what = {"text": "text", "numbers": "number(s), digits", "choice": " / ".join(f.options), "yes_no": "yes / no"}
        need = "REQUIRED" if f.required else ("optional, ask once" if f.ask_once else "optional")
        rng = f" ({f.min}-{f.max})" if f.kind == "numbers" and f.min is not None and f.max is not None else ""
        alias = f"; {', '.join(f'{k} = {v}' for k, v in f.aliases.items())}" if f.aliases else ""
        hint = f"; {f.hint}" if f.hint else ""
        lines.append(f"- [{f.id}] {f.label}: {what[f.kind]}{rng}{alias}; {need}{hint}")
    return "\n".join(lines)
