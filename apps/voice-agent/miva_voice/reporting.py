"""When MIVA leaves a bridge: hand the call transcript to the backend (learning loop -> summarizer). While MIVA is on
it: who is in the call (POST /meetings/roster, meet/roster_report.py).

`MeetingReporter` is the port; `HttpMeetingReporter` posts a `MeetingTranscript` to the backend's
POST /meetings/transcript with the shared bearer token. A failed post never fails leaving the call: the transcript
stays on disk (`conversation.transcript_dir`, one JSONL per session) and the failure is logged.
Speaker addresses are dropped before sending: the summary needs names and roles, not emails.
"""

from __future__ import annotations

import logging
from typing import Protocol

import httpx
from miva_config import Settings
from miva_contracts import Utterance
from miva_contracts.incident import BridgeRoster, MeetingTranscript

log = logging.getLogger(__name__)


class MeetingReporter(Protocol):
    async def meeting_ended(self, transcript: MeetingTranscript) -> bool: ...
    async def bridge_roster(self, roster: BridgeRoster) -> bool: ...


def build_transcript(
    utterances: list[Utterance], *, incident_id: str, session_id: str, meet_url: str | None
) -> MeetingTranscript:
    final = [
        u.model_copy(update={"speaker": u.speaker.model_copy(update={"email": None})}) for u in utterances if u.is_final
    ]
    final = final[-5000:]
    return MeetingTranscript(
        incident_id=incident_id,
        session_id=session_id,
        meet_url=meet_url,
        started_at=final[0].ts if final else None,
        utterances=final,
    )


class HttpMeetingReporter:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None, timeout_s: float = 15.0) -> None:
        self.url = f"{cfg.backend_url.rstrip('/')}/meetings/transcript"
        self.roster_url = f"{cfg.backend_url.rstrip('/')}/meetings/roster"
        tok = cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None
        self.headers = {"Authorization": f"Bearer {tok}"} if tok else {}
        self.http = client or httpx.AsyncClient(timeout=timeout_s)

    async def meeting_ended(self, transcript: MeetingTranscript) -> bool:
        try:
            r = await self.http.post(
                self.url,
                content=transcript.model_dump_json(),
                headers=self.headers | {"Content-Type": "application/json"},
            )
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning(
                "could not hand the transcript to the backend (kept on disk)",
                extra={
                    "incident_id": transcript.incident_id,
                    "session_id": transcript.session_id,
                    "error": repr(e)[:200],
                },
            )
            return False
        log.info(
            "transcript handed to the backend",
            extra={"incident_id": transcript.incident_id, "utterances": len(transcript.utterances)},
        )
        return True

    async def bridge_roster(self, roster: BridgeRoster) -> bool:
        """Who is on the bridge now (the consoles' live bridges). Raises on failure: the caller logs and goes on."""
        r = await self.http.post(
            self.roster_url, content=roster.model_dump_json(),
            headers=self.headers | {"Content-Type": "application/json"}, timeout=5.0,
        )  # fmt: skip
        r.raise_for_status()
        return True

    async def aclose(self) -> None:
        await self.http.aclose()
