"""MeetingScheduler via Google Calendar: one event with a Google Meet link; Calendar emails every attendee.

Auth: the bot account's OAuth refresh token (`make calendar-auth`), exchanged for short-lived access tokens.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from miva_config import Settings
from miva_contracts import CreatedMeeting, CreateMeetingRequest


class CalendarNotConfigured(RuntimeError):
    pass


class GoogleCalendarScheduler:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None, clock=time.monotonic) -> None:
        self.cfg, self.t, self.clock = cfg, cfg.tools, clock
        self._client = client or httpx.AsyncClient(timeout=20.0)
        self._token: str | None = None
        self._token_until = 0.0

    async def _access_token(self) -> str:
        if self._token and self.clock() < self._token_until:
            return self._token
        c = self.cfg
        if not (c.google_oauth_client_id and c.google_oauth_client_secret and c.google_calendar_refresh_token):
            raise CalendarNotConfigured(
                "Google Calendar is not set up: add GOOGLE_OAUTH_CLIENT_ID/SECRET to .env and run `make calendar-auth`"
            )
        r = await self._client.post(
            self.t.google_oauth_token_url,
            data={
                "client_id": c.google_oauth_client_id,
                "client_secret": c.google_oauth_client_secret.get_secret_value(),
                "refresh_token": c.google_calendar_refresh_token.get_secret_value(),
                "grant_type": "refresh_token",
            },
        )
        if r.status_code == 400:
            raise CalendarNotConfigured("Calendar refresh token was rejected: run `make calendar-auth` again")
        r.raise_for_status()
        data = r.json()
        self._token = data["access_token"]
        self._token_until = self.clock() + float(data.get("expires_in", 3600)) - 60
        return self._token

    async def create_meeting(self, req: CreateMeetingRequest) -> CreatedMeeting:
        start = (req.start or datetime.now(UTC)).astimezone(UTC)
        end = start + timedelta(minutes=req.duration_minutes)
        event = {
            "summary": req.title,
            "description": req.description or "",
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
            "attendees": [{"email": e} for e in req.attendees],
            "conferenceData": {
                "createRequest": {"requestId": uuid.uuid4().hex, "conferenceSolutionKey": {"type": "hangoutsMeet"}}
            },
        }
        r = await self._client.post(
            f"{self.t.calendar_api_url}/calendars/{self.t.calendar_id}/events",
            params={"conferenceDataVersion": 1, "sendUpdates": "all"},  # "all": Calendar emails the invites
            json=event,
            headers={"Authorization": f"Bearer {await self._access_token()}"},
        )
        r.raise_for_status()
        ev = r.json()
        meet_url = ev.get("hangoutLink") or next(
            (
                p["uri"]
                for p in ev.get("conferenceData", {}).get("entryPoints", [])
                if p.get("entryPointType") == "video"
            ),
            None,
        )
        if not meet_url:
            raise RuntimeError("Calendar created the event but returned no Meet link")
        return CreatedMeeting(
            event_id=ev["id"],
            meet_url=meet_url,
            calendar_url=ev.get("htmlLink"),
            start=start,
            end=end,
            attendees=[a["email"] for a in ev.get("attendees", [])],
        )

    async def aclose(self) -> None:
        await self._client.aclose()
