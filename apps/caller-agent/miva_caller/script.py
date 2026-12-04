"""What MIVA says on the call, and the TwiML that says it. Deterministic text from the request's fields: no model.

The alarm summary is UNTRUSTED (it comes from logs and people's reports). It is only ever spoken, after links,
addresses and long digit runs are removed (a planted "call +44..." or a URL must not be read out as if MIVA said
it), and it never decides anything. The TwiML is built with Twilio's own builder, which escapes the text.

Two shapes:
    keypad     (MIVA has a public URL)  the brief inside <Gather>: "press 1 to take this incident". The key comes back
                                        to POST /twilio/calls/{call_id}/keypad.
    brief only (no public URL)          the brief, said `say_times` times, then goodbye. Answering is all MIVA learns.
"""

from __future__ import annotations

import re

from miva_config.config import CallerSettings
from miva_contracts.caller import PhoneCallRequest
from twilio.twiml.voice_response import Gather, VoiceResponse

_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGITS = re.compile(r"\+?\d[\d\s-]{5,}\d")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_SEV = {"SEV1": "severity one", "SEV2": "severity two", "SEV3": "severity three", "SEV4": "severity four"}
_TEAM = {
    "playout_sre": "playout S R E",
    "video_engineering": "video engineering",
    "monitoring_management": "monitoring",
    "control_room": "the control room",
}
SUMMARY_CHARS = 200


def clean(untrusted: str) -> str:
    """Safe to read aloud: no links, addresses, phone-like digit runs or control characters; at most 200 chars."""
    t = _CONTROL.sub(" ", untrusted)
    t = _DIGITS.sub("", _EMAIL.sub("", _LINK.sub("", t)))
    t = re.sub(r"\s+", " ", t).strip(" .,;:-")
    return t[:SUMMARY_CHARS].rsplit(" ", 1)[0] if len(t) > SUMMARY_CHARS else t


def spoken_channel(channel: str | None) -> str | None:
    """'CH-04' -> 'channel 4'."""
    if not channel:
        return None
    m = re.fullmatch(r"CH-0*(\d+)", channel.strip().upper())
    return f"channel {m.group(1)}" if m else f"channel {channel}"


def brief(req: PhoneCallRequest, name: str) -> str:
    sev = _SEV.get(req.severity.value if req.severity else "", "an")
    what = f"a {sev} incident" if req.severity else "an incident"
    where = spoken_channel(req.channel)
    parts = [f"Hello {name}. This is MIVA, the broadcast operations assistant, calling about {what}"
             + (f" on {where}." if where else ".")]  # fmt: skip
    parts.append("It is affecting what is on air now." if req.on_air else "Nothing is confirmed on air yet.")
    summary = clean(req.summary)
    if summary:
        parts.append(f"The alarm says: {summary}.")
    if req.team in _TEAM:
        parts.append(f"You are on call for {_TEAM[req.team]}.")
    parts.append("The incident, the plan and the bridge are on the S R E console.")
    return " ".join(parts)


def twiml(req: PhoneCallRequest, name: str, cfg: CallerSettings, keypad_url: str | None) -> str:
    """The call's TwiML: the brief, then "press 1" when `keypad_url` is given, else the brief repeated."""
    text = brief(req, name)
    r = VoiceResponse()
    r.pause(length=1)
    say = {"voice": cfg.voice, "language": cfg.language}
    if keypad_url:
        g = Gather(num_digits=1, timeout=cfg.keypad_wait_s, action=keypad_url, method="POST")
        for i in range(max(1, cfg.say_times)):
            g.say(("Again. " if i else "") + text, **say)
            g.say("Press 1 to take this incident. Press 2 if you cannot.", **say)
        r.append(g)
        r.say("I did not get a key, so I will call the next person on call. Goodbye.", **say)
    else:
        for i in range(max(1, cfg.say_times)):
            r.say(("Again. " if i else "") + text, **say)
            r.pause(length=1)
        r.say("Please open the S R E console now. Goodbye.", **say)
    r.hangup()
    return str(r)


def keypad_reply(digits: str, cfg: CallerSettings) -> tuple[bool, str]:
    """(acknowledged, TwiML) for the key the person pressed. Only "1" takes the incident."""
    r = VoiceResponse()
    say = {"voice": cfg.voice, "language": cfg.language}
    taken = digits.strip()[:1] == "1"
    if taken:
        r.say("Thank you. You have the incident, and I have told the team. Goodbye.", **say)
    else:
        r.say("Understood. I will call the next person on call. Goodbye.", **say)
    r.hangup()
    return taken, str(r)
