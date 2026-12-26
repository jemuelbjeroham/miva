"""Chrome lifecycle (Playwright, persistent profile so the MIVA Google sign-in survives restarts).

Local Mac: a visible Chrome window (headless=False) using the installed Google Chrome.
VM: the same, under Xvfb, with PulseAudio virtual devices (see docker/meet-bot).
"""

from __future__ import annotations

import logging
from pathlib import Path

from miva_config.config import MeetSettings
from playwright.async_api import BrowserContext, Playwright, async_playwright

log = logging.getLogger(__name__)

CHROME_ARGS = [
    "--use-fake-ui-for-media-stream",  # auto-accept mic/camera prompts
    "--autoplay-policy=no-user-gesture-required",
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
]


def launch_options(cfg: MeetSettings) -> tuple[list[str], list[str]]:
    """(extra Chrome args, Playwright default args to drop).

    Muting is explicit: Playwright only adds --mute-audio in headless mode, so a visible window would otherwise
    play the meeting through the Mac speakers. Muting only silences playback; the page bridge taps audio inside
    the page, so MIVA still hears everything. The PulseAudio backend records the speaker sink, so it never mutes.

    The fake capture device is for the page bridge only (a device always exists; the bridge replaces its audio).
    With PulseAudio, Chrome must open the real default source `miva_mic`: the fake device would put Chrome's test
    beep on the call instead of MIVA's voice (seen on GKE 2026-12-26).
    """
    page = cfg.audio_backend == "page"
    mute = cfg.mute_output and page
    args = list(CHROME_ARGS)
    if page:
        args.append("--use-fake-device-for-media-stream")
    ignore = ["--enable-automation"]
    if mute:
        args.append("--mute-audio")
    else:
        ignore.append("--mute-audio")
    if cfg.viewport_width and cfg.viewport_height:
        args.append(f"--window-size={cfg.viewport_width},{cfg.viewport_height}")
    else:
        args.append("--start-maximized")
    return args, ignore


def viewport(cfg: MeetSettings) -> dict[str, int] | None:
    """Fixed viewport only when both sizes are set; otherwise the page follows the window."""
    if cfg.viewport_width and cfg.viewport_height:
        return {"width": cfg.viewport_width, "height": cfg.viewport_height}
    return None


class BrowserSession:
    def __init__(self, cfg: MeetSettings, *, profile_dir: Path | None = None) -> None:
        self.cfg = cfg
        self.profile_dir = Path(profile_dir or cfg.chrome_profile_dir)
        self._pw: Playwright | None = None
        self.context: BrowserContext | None = None

    async def __aenter__(self) -> BrowserSession:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        args, ignore = launch_options(self.cfg)
        self._pw = await async_playwright().start()
        self.context = await self._pw.chromium.launch_persistent_context(
            str(self.profile_dir),
            channel=None if self.cfg.chrome_channel == "chromium" else self.cfg.chrome_channel,
            headless=self.cfg.headless,
            viewport=viewport(self.cfg),
            no_viewport=viewport(self.cfg) is None,
            args=args,
            ignore_default_args=ignore,
            permissions=["microphone", "camera"],
            bypass_csp=True,  # lets the page audio bridge run inside Meet
        )
        log.info("browser started", extra={"channel": self.cfg.chrome_channel, "headless": self.cfg.headless})
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self.context:
            await self.context.close()
        if self._pw:
            await self._pw.stop()
        log.info("browser stopped")
