"""Local tools (Mac first):

uv run --package miva-voice-agent python -m miva_voice signin      # one-time Google sign-in for the MIVA account
uv run --package miva-voice-agent python -m miva_voice harness     # open the fake Meet page and join it
uv run --package miva-voice-agent python -m miva_voice new         # create a Meet, print the link, join it
uv run --package miva-voice-agent python -m miva_voice join URL    # join a real Meet and print the transcript
uv run --package miva-voice-agent python -m miva_voice calibrate URL  # summarise tile text + changes to fix selectors
"""

from __future__ import annotations

import argparse
import asyncio

from miva_config import settings
from miva_contracts import JoinRequest

from .core.topics import ACTIVE_SPEAKERS, AUDIO_MIX, AUDIO_TRACK, PARTIAL, ROSTER, UTTERANCE


async def _signin() -> None:
    from .meet.browser import BrowserSession

    async with BrowserSession(settings().meet) as b:
        page = b.context.pages[0] if b.context.pages else await b.context.new_page()
        await page.goto("https://accounts.google.com/")
        print("Sign in as the MIVA account in the Chrome window, then close the window.")
        await page.wait_for_event("close", timeout=0)


async def _run(url: str, incident: str | None, *, fake: bool, auto_admit: bool = False) -> None:
    from .application import VoiceAgentApplication

    cfg = settings()
    meet: dict[str, object] = {}
    if fake:
        meet["selector_profile"] = "fake"
    if auto_admit:
        meet["auto_admit"] = True
    if meet:
        cfg = cfg.model_copy(update={"meet": cfg.meet.model_copy(update=meet)})
    async with VoiceAgentApplication(cfg) as va:
        session = await va.join(JoinRequest(meet_url=url, incident_id=incident, domain_restricted=not fake))
        sub = session.p.bus.subscribe(UTTERANCE)
        print(f"joined {url} as {session.session_id}. Ctrl-C to leave.")
        monitor = asyncio.create_task(_monitor(session))
        try:
            async for ev in sub:
                u = ev.utterance
                print(f"[{u.ts:%H:%M:%S}] {u.speaker.display_name} ({u.speaker.trust}): {u.text}")
        finally:
            monitor.cancel()


async def _monitor(session, every_s: float = 3.0) -> None:
    """Live health line: is meeting audio reaching MIVA, how loud, is speech being transcribed."""
    from .audio.pcm import dbfs, to_float

    bus = session.p.bus
    mix, tracks, partials = bus.subscribe(AUDIO_MIX, 4096), bus.subscribe(AUDIO_TRACK, 4096), bus.subscribe(PARTIAL)
    speakers, rosters = bus.subscribe(ACTIVE_SPEAKERS, 4096), bus.subscribe(ROSTER, 64)
    last_partial, names, self_names, heard = "", {}, set(), set()
    while True:
        await asyncio.sleep(every_s)
        chunks, peak, track_ids = 0, -120.0, set()
        while (c := mix.get_nowait()) is not None:
            chunks += 1
            peak = max(peak, dbfs(to_float(c.pcm)))
        while (c := tracks.get_nowait()) is not None:
            track_ids.add(c.source_id)
        while (pt := partials.get_nowait()) is not None:
            last_partial = pt.text
        while (r := rosters.get_nowait()) is not None:
            names = {p.participant_id: p.name or p.participant_id for p in r.participants}
            self_names = {names[p.participant_id] for p in r.participants if p.is_self}
        heard.clear()
        while (sp := speakers.get_nowait()) is not None:
            heard |= sp.participant_ids
        try:
            st = await session.p.bridge.state()
        except Exception:
            st = {}
        print(
            f"  [audio] webrtc={st.get('pcs', '?')} track_events={st.get('trackEvents', '?')} "
            f"tapped={st.get('tracks', '?')} audio_ctx={st.get('ctx', '?')} chunks={chunks} "
            f"active_tracks={len(track_ids)} peak={peak:.0f} dBFS | state={session.p.controller.state.state}"
            + f" | speaking={','.join(sorted(names.get(i, i) for i in heard)) or '-'}"
            + f" self={','.join(sorted(self_names)) or '?'}"
            + (f' | hearing: "{last_partial[-60:]}"' if last_partial else "")
        )


async def _new(incident: str | None) -> None:
    from .meet.browser import BrowserSession
    from .meet.join import create_meeting

    async with BrowserSession(settings().meet) as b:  # the profile allows one Chrome at a time: create, close, join
        page = b.context.pages[0] if b.context.pages else await b.context.new_page()
        link = await create_meeting(page)
    bar = "=" * 64
    print(f"\n{bar}\n  MIVA created a meeting. Join it from another device or browser:\n\n    {link}\n")
    print("  MIVA is the host: it sets this meeting to Open (no knocking) and admits anyone still waiting.")
    print(f"  Then say 'MIVA, ...' to talk to it.\n{bar}\n")
    await _run(link, incident, fake=False, auto_admit=True)


async def _harness() -> None:
    from .meet.harness import HarnessServer

    with HarnessServer() as srv:
        print(
            f"fake meet at {srv.url} (open devtools and call harness.setSpeaking(['p-asha']), "
            "harness.remoteVoice(), harness.startShare())"
        )
        await _run(srv.url, None, fake=True)


async def _calibrate(url: str) -> None:
    from .meet.browser import BrowserSession
    from .meet.calibrate import TileProbe, format_sample
    from .meet.join import JoinFlow
    from .meet.selectors import MEET

    async with BrowserSession(settings().meet) as b:
        page = b.context.pages[0] if b.context.pages else await b.context.new_page()
        await JoinFlow(page, MEET).join(url)
        probe = TileProbe(page)
        await probe.install()
        print("In the call. Stay silent ~6 s, talk ~6 s, silent again. A tile summary prints every 2 s (Ctrl-C).")
        started = asyncio.get_running_loop().time()
        while True:
            await asyncio.sleep(2)
            elapsed = asyncio.get_running_loop().time() - started
            print(f"\n===== t={elapsed:4.0f}s =====")
            print(format_sample(await probe.sample()))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="miva_voice")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("signin")
    sub.add_parser("harness")
    n = sub.add_parser("new")
    n.add_argument("--incident")
    j = sub.add_parser("join")
    j.add_argument("url")
    j.add_argument("--incident")
    c = sub.add_parser("calibrate")
    c.add_argument("url")
    a = ap.parse_args(argv)
    coro = {
        "signin": lambda: _signin(),
        "harness": lambda: _harness(),
        "new": lambda: _new(a.incident),
        "join": lambda: _run(a.url, a.incident, fake=False),
        "calibrate": lambda: _calibrate(a.url),
    }[a.cmd]()
    try:
        asyncio.run(coro)
    except KeyboardInterrupt:
        pass
    return 0
