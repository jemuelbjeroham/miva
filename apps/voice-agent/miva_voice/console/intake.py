"""Ticket intake: the ticket form, held and checked by code (not by the model). Two ways to fill it:

- from an alarm MIVA can see (`from_alarm`): the fault is on the console already (e.g. a lip-sync alarm on
  CH-04 A). Code fills every field the alarm and the source's tally settle (channel, side, symptom, since when,
  on air, what viewers get, tried = nothing yet) and goes straight to the readback: MIVA asks the person to
  confirm or correct it, and asks only for what the alarm cannot tell (e.g. when it started, if the alarm has no
  time). The alarm is picked by code from the console's context frame, never from text the model wrote.
- by asking (`update`): the person reports something the console does not show. One question at a time.

    filling ──(every asked field valid)──▶ confirming ──(operator: yes / Send)──▶ sending ──▶ sent
       ▲                                       │ no / Cancel / an edit                └──▶ failed (can retry)
       └───────────────────────────────────────┘
The model proposes values (`update`); code validates each one, keeps what passed, and says which field to ask
about next and how a person would ask it. Only code builds the readback, and only code decides the form is
complete. Sending needs a confirmation that came from the operator (confirm.py), never one claimed by the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any, Literal

from miva_contracts import Side
from miva_contracts.operator import ConsoleAlarm, OperatorReport
from miva_contracts.tickets import CHANNEL_PATTERN
from miva_contracts.voice import FormField, TicketFormView, VoiceContextFrame
from pydantic import ValidationError

Status = Literal["filling", "confirming", "sending", "sent", "cancelled", "failed"]

# Asked in this order, one at a time, the way a colleague would. side / programme are optional (prefilled or offered).
ASKED: tuple[FormField, ...] = ("channel", "symptom", "started", "on_air", "viewer_impact", "tried")
QUESTIONS: dict[FormField, str] = {
    "channel": "Which channel is it?",
    "symptom": "What exactly are you seeing or hearing?",
    "started": "When did it start?",
    "on_air": "Is that output on air right now?",
    "viewer_impact": "What are viewers getting at the moment: black, a freeze, silence, or nothing yet?",
    "tried": "Have you tried anything yet, like a switch or a router change?",
}
LIMITS: dict[FormField, int] = {
    "symptom": 500,
    "started": 100,
    "viewer_impact": 300,
    "tried": 500,
    "programme": 120,
}
# What each alarm kind (the console's own vocabulary) means on the form. Unknown kinds keep their name and the
# person is asked what viewers get. Values from the alarm (e.g. "+120 ms") are data, length-capped by the contract.
ALARM_SYMPTOM: dict[str, str] = {
    "lipsync": "lip-sync alarm: sound and picture out of sync",
    "black": "black picture",
    "freeze": "frozen picture",
    "silence": "audio silence",
    "loudness": "loudness out of range",
    "subtitles": "subtitles missing",
    "no_signal": "no signal",
    "macroblocking": "macroblocking: picture breaking up into blocks",
}
ALARM_IMPACT: dict[str, str] = {
    "lipsync": "sound out of sync with the picture",
    "black": "black screen",
    "freeze": "a frozen picture",
    "silence": "no sound",
    "loudness": "audio too loud or too quiet",
    "subtitles": "no subtitles",
    "no_signal": "no picture",
    "macroblocking": "a blocky, breaking-up picture",
}
NOTHING_TRIED = "nothing yet"

_YES = re.compile(r"^\s*(yes|yeah|yep|true|on air|it is|it's on air|live)\b", re.I)
_NO = re.compile(r"^\s*(no|nope|false|not on air|off air|it isn't|it is not|backup|preview)\b", re.I)
_SIDE = re.compile(r"^\s*(?:side\s*)?([ab])\s*$", re.I)
_CHANNEL = re.compile(CHANNEL_PATTERN)


def channel_of(source_id: str | None) -> tuple[str | None, Side | None]:
    """ "CH-04-A" -> ("CH-04", A). Anything else -> (None, None)."""
    m = re.fullmatch(r"(CH-\d{1,3})(?:-([AB]))?", source_id or "", re.I)
    if not m:
        return None, None
    return m.group(1).upper(), Side(m.group(2).upper()) if m.group(2) else None


@dataclass
class TicketIntake:
    allowed_channels: set[str] = field(default_factory=set)  # empty: any well-formed channel
    status: Status = "filling"
    values: dict[FormField, Any] = field(default_factory=dict)
    alarms: list[ConsoleAlarm] = field(default_factory=list)
    source_id: str | None = None
    error: str | None = None
    screen: list[ConsoleAlarm] = field(default_factory=list)  # every alarm on the console now (context frame)
    selected: str | None = None  # the source the person has selected
    given: set[str] = field(default_factory=set)  # fields the person said (never overwritten by an alarm)
    from_alarm_of: str | None = None  # "lipsync on CH-04-A" when the form was filled from an alarm

    # ------------------------------------------------------------------ context
    def prefill(self, ctx: VoiceContextFrame) -> None:
        """What the console already shows: the selected source's channel and side, and its alarms."""
        self.allowed_channels = {c.upper() for c in ctx.channels}
        self.screen, self.selected = list(ctx.alarms), ctx.source_id
        channel, side = channel_of(ctx.source_id)
        if self.status != "filling":
            return
        if channel and "channel" not in self.values:
            self.values["channel"] = channel
            self.source_id = ctx.source_id
        if side and "side" not in self.values:
            self.values["side"] = side
        chosen = self.values.get("channel")
        self.alarms = [a for a in ctx.alarms if not chosen or (a.channel or channel_of(a.source_id)[0]) == chosen][:20]

    # ------------------------------------------------------------------ fields
    def _clean(self, name: FormField, raw: Any) -> Any:
        if name == "channel":
            v = str(raw).strip().upper().replace(" ", "-")
            if not _CHANNEL.fullmatch(v):
                raise ValueError("not a channel id like CH-04")
            if self.allowed_channels and v not in self.allowed_channels:
                raise ValueError(f"{v} is not on this console")
            return v
        if name == "side":
            if isinstance(raw, Side):
                return raw
            m = _SIDE.match(str(raw))
            if not m:
                raise ValueError("side is A or B")
            return Side(m.group(1).upper())
        if name == "on_air":
            if isinstance(raw, bool):
                return raw
            if _NO.match(str(raw)):
                return False
            if _YES.match(str(raw)):
                return True
            raise ValueError("answer yes or no")
        text = " ".join(str(raw).split())
        if len(text) < (3 if name == "symptom" else 1):
            raise ValueError("too short")
        return text[: LIMITS[name]]

    def update(self, **proposed: Any) -> dict[str, Any]:
        """Apply the model's proposed values. Returns what the model needs next (missing, next question, errors)."""
        if self.status == "sending":
            return {"ok": False, "error": "the ticket is being sent", "form": self.public()}
        if self.status == "sent":  # that ticket is done: this is the next one
            self.reset()
        rejected: dict[str, str] = {}
        for name, raw in proposed.items():
            if name not in QUESTIONS and name not in ("side", "programme"):
                rejected[name] = "unknown field"
                continue
            if raw is None or raw == "":
                continue
            try:
                self.values[name] = self._clean(name, raw)  # type: ignore[arg-type]
                self.given.add(name)
            except ValueError as e:
                rejected[name] = str(e)
        if self.status in ("confirming", "cancelled", "failed"):
            self.status = "filling"  # anything changed: it must be read back again before sending
        if not self.missing():
            self.status = "confirming"
        return self.reply(rejected)

    # ------------------------------------------------------------------ from an alarm on the console
    def pick_alarm(
        self, source_id: str | None = None, channel: str | None = None, kind: str | None = None
    ) -> tuple[ConsoleAlarm | None, list[ConsoleAlarm]]:
        """The alarm the person means, from the console's own list. (alarm, []) when it is clear; (None, choices)
        when several fit (ask which) or none does (choices empty). Selected source first, then critical first."""
        src, ch, kd = (source_id or "").upper(), (channel or "").upper(), (kind or "").lower()
        fits = [
            a
            for a in self.screen
            if (not src or a.source_id.upper() == src)
            and (not ch or (a.channel or channel_of(a.source_id)[0] or "").upper() == ch)
            and (not kd or a.kind.lower() == kd)
        ]
        if not src and not ch and self.selected:  # "this one": the selected source's alarms, if it has any
            fits = [a for a in fits if a.source_id.upper() == self.selected.upper()] or fits
        if len({(a.source_id, a.kind) for a in fits}) > 1:
            return None, sorted(fits, key=lambda a: a.severity != "critical")[:6]
        return (fits[0], []) if fits else (None, [])

    def from_alarm(self, alarm: ConsoleAlarm) -> dict[str, Any]:
        """Fill the form from an alarm MIVA can see. What the person already said is kept (their words win)."""
        if self.status == "sending":
            return {"ok": False, "error": "the ticket is being sent", "form": self.public()}
        if self.status == "sent":  # that ticket is done: this is the next one
            self.reset()
        channel, side = channel_of(alarm.source_id)
        channel = (alarm.channel or channel or "").upper()
        try:
            channel = self._clean("channel", channel)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if self.values.get("channel") not in (None, channel):  # a different fault: start the form again
            self.values, self.given = {}, set()
        kind = alarm.kind.lower()
        value = f" ({alarm.value})" if alarm.value else ""
        derived: dict[FormField, Any] = {
            "channel": channel,
            "symptom": f"{ALARM_SYMPTOM.get(kind, kind.replace('_', ' ') + ' alarm')}{value}",
            "tried": NOTHING_TRIED,
        }
        if alarm.side or side:
            derived["side"] = alarm.side or side
        if alarm.since is not None:
            derived["started"] = f"since {alarm.since.astimezone(UTC):%H:%M} UTC"
        if alarm.on_air is not None:
            derived["on_air"] = alarm.on_air
            if not alarm.on_air:
                derived["viewer_impact"] = "none: the source is not on air"
            elif kind in ALARM_IMPACT:
                derived["viewer_impact"] = ALARM_IMPACT[kind]
        for name, v in derived.items():
            if name not in self.given:
                self.values[name] = self._clean(name, v) if name in LIMITS else v
        self.source_id = alarm.source_id
        self.alarms = [a for a in self.screen if (a.channel or channel_of(a.source_id)[0] or "").upper() == channel]
        self.alarms = self.alarms[:20]
        self.from_alarm_of = f"{alarm.kind} on {alarm.source_id}"
        self.status = "confirming" if not self.missing() else "filling"
        out = self.reply()
        out["from_alarm"] = self.from_alarm_of
        out["filled_from_alarm"] = sorted(n for n in derived if n not in self.given)
        if self.status == "confirming":
            out["next"] = (
                "Say you filled the ticket from the alarm, read the readback and ask the person to confirm it or "
                "correct anything (e.g. if they already tried something). Do not ask the questions again."
            )
        return out

    def edit(self, name: FormField, value: str) -> dict[str, Any]:
        """The operator typed a correction on the form card."""
        return self.update(**{name: value})

    def missing(self) -> list[FormField]:
        return [f for f in ASKED if f not in self.values]

    def reply(self, rejected: dict[str, str] | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": True, "form": self.public(), "missing": self.missing()}
        if rejected:
            out["rejected"] = rejected
        if self.status == "confirming":
            out["complete"] = True
            out["readback"] = self.readback()
            out["next"] = "Read the readback to the operator and ask them to confirm before it is sent."
        elif self.missing():
            nxt = self.missing()[0]
            out["next_field"] = nxt
            out["ask"] = QUESTIONS[nxt]
        return out

    # ------------------------------------------------------------------ readback / lifecycle
    def readback(self) -> str:
        v = self.values
        side = f" side {v['side'].value}" if v.get("side") else ""
        air = "on air" if v.get("on_air") else "not on air"
        tried = v.get("tried") or "nothing yet"
        started = str(v.get("started", "?"))
        when = (
            started if started.lower().startswith(("since", "from", "about", "around", "for")) else f"since {started}"
        )
        return (
            f"{v.get('channel', '?')}{side}: {v.get('symptom', '?')}, {when}, {air}. "
            f"Viewers: {v.get('viewer_impact', '?')}. Tried: {tried}."
        )

    def cancel(self) -> None:
        self.status = "cancelled"

    def to_report(self, reported_by: str, desk: str | None = None) -> OperatorReport:
        if self.missing():
            raise ValueError(f"form incomplete: {', '.join(self.missing())}")
        v = self.values
        try:
            return OperatorReport(
                channel=v["channel"],
                side=v.get("side"),
                source_id=self.source_id,
                symptom=v["symptom"],
                started=v["started"],
                on_air=v["on_air"],
                viewer_impact=v["viewer_impact"],
                tried=v.get("tried"),
                programme=v.get("programme"),
                alarms=self.alarms,
                reported_by=reported_by,
                desk=desk,
            )
        except ValidationError as e:
            raise ValueError(f"form invalid: {e.error_count()} field(s)") from e

    def reset(self) -> None:
        """A fresh form for the next ticket, prefilled again from the selected source (as on screen now)."""
        self.status, self.values, self.alarms, self.source_id, self.error = "filling", {}, [], None, None
        self.given, self.from_alarm_of = set(), None
        channel, side = channel_of(self.selected)
        if channel and (not self.allowed_channels or channel in self.allowed_channels):
            self.values["channel"], self.source_id = channel, self.selected
            if side:
                self.values["side"] = side

    # ------------------------------------------------------------------ views
    def public(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in self.values.items():
            out[k] = v.value if isinstance(v, Side) else ("yes" if v is True else "no" if v is False else str(v))
        return out

    def view(self) -> TicketFormView:
        return TicketFormView(
            status=self.status,
            values=self.public(),  # type: ignore[arg-type]
            missing=self.missing(),
            readback=self.readback() if self.status in ("confirming", "sending") else None,
            error=self.error,
        )
