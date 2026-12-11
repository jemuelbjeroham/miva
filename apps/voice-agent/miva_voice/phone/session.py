"""One phone call's session in miva-wss: who is on it, what the console sees, and what reaches the agent.

`CallSession` is the single writer of the call's console view (`PhoneCallView`) and its live transcript; every change
goes to the backend through the `CallReporter`. Events for the agent (the owner's reply from the console) arrive in
`inbox`. The number is kept here for memory and briefs, and shown to the console only masked.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime

from miva_contracts.call_audio import CallAudioHello, OwnerReply, ReportResult, ReportUpdate
from miva_contracts.console import PhoneCallView, PhoneTakenMessage, PhoneTranscriptLine
from miva_contracts.phone import mask

from .forms import FormState
from .reporter import CallReporter


def now() -> datetime:
    return datetime.now(UTC)


def party_label(hello: CallAudioHello) -> str:
    return hello.name or (mask(hello.number) if hello.number else "an unknown number")


@dataclass
class Transcript:
    """The call's turns as they grow (Gemini Live transcribes both sides), each sent to the console as it changes."""

    session_id: str
    lines: list[PhoneTranscriptLine] = field(default_factory=list)

    def add(self, speaker: str, text: str) -> PhoneTranscriptLine | None:
        if not text:
            return None
        last = self.lines[-1] if self.lines else None
        if last is not None and last.speaker == speaker and not last.final:
            last.text += text  # Live sends the turn in pieces, spacing included
            last.at = now()
            return last
        if last is not None and not last.final:
            last.final = True
        line = PhoneTranscriptLine(session_id=self.session_id, turn=len(self.lines), speaker=speaker,  # type: ignore[arg-type]
                                   text=text.lstrip(), at=now())  # fmt: skip
        self.lines.append(line)
        return line

    def close(self) -> PhoneTranscriptLine | None:
        if self.lines and not self.lines[-1].final:
            self.lines[-1].final = True
            return self.lines[-1]
        return None

    def text(self) -> str:
        who = {"caller": "Caller", "miva": "MIVA"}
        return "\n".join(f"{who[x.speaker]}: {x.text.strip()}" for x in self.lines if x.text.strip())


class CallSession:
    def __init__(self, session_id: str, hello: CallAudioHello, reporter: CallReporter) -> None:
        self.session_id, self.hello, self.reporter = session_id, hello, reporter
        self.view = PhoneCallView(session_id=session_id, subject=hello.subject, direction=hello.direction,
                                  party=party_label(hello), started_at=now())  # fmt: skip
        self.transcript = Transcript(session_id)
        self.inbox: asyncio.Queue[OwnerReply] = asyncio.Queue()
        self.form: FormState | None = None  # a call cue's form, when its voice is filling one

    def start_form(self, form: FormState) -> None:
        """The form is ready; the console shows it only once the voice starts filling it (a caller who only leaves a
        message never gets a form)."""
        self.form = form

    def report(self, upd: ReportUpdate) -> ReportResult:
        """fill_report / submit_report (through MCP): code checks each value; the console sees the form fill."""
        if self.form is None:
            return ReportResult(ok=False, error="there is no form on this call")
        unknown = self.form.fill([(e.field, e.value) for e in upd.entries])
        res = self.form.submit() if upd.submit else self.form.status(unknown)
        self.update(report=self.form.view())
        return res

    def publish(self) -> None:
        self.reporter.call(self.view.model_copy(deep=True))

    def update(self, **changes) -> None:
        for k, v in changes.items():
            setattr(self.view, k, v)
        self.publish()

    def heard(self, speaker: str, text: str) -> None:
        if (line := self.transcript.add(speaker, text)) is not None:
            self.reporter.line(line.model_copy())

    def turn_over(self) -> None:
        if (line := self.transcript.close()) is not None:
            self.reporter.line(line.model_copy())

    def owner_asked(self, reason: str) -> None:
        self.update(status="waiting_owner", owner_request=reason, owner_reply=None)

    def message_taken(self, text: str, caller_name: str | None, callback: str | None) -> None:
        msgs = [*self.view.messages, PhoneTakenMessage(text=text, caller_name=caller_name, callback=callback, at=now())]
        self.update(messages=msgs)

    def owner_replied(self, reply: OwnerReply) -> None:
        self.update(owner_reply=reply.decision, status="owner_taking" if reply.decision == "take" else "talking")
        self.inbox.put_nowait(reply)
