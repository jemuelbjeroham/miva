"""DOM selectors, grouped in profiles.

`meet` is a best-effort profile for meet.google.com. Meet's markup is obfuscated and changes without notice:
run `make meet-calibrate URL=...` against a live call and update the values marked CALIBRATE.
`fake` matches the local harness page (miva_voice/meet/harness) used by tests and offline development.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SelectorProfile:
    name: str
    join_buttons: tuple[str, ...]  # tried in order
    dismiss_buttons: tuple[str, ...]
    camera_off: str
    in_call: str  # present once we are in the call
    leave: str
    tile: str  # one per participant; carries the participant id attribute
    tile_id_attr: str
    tile_name: str  # inside a tile
    tile_speaking: str  # inside a tile, present while that participant speaks
    tile_self: str  # inside/on the bot's own tile
    tile_presenting: str
    presentation_tile: str
    presentation_video: str
    presenter_name: str
    chat_open: str
    chat_input: str
    admit_buttons: tuple[str, ...]  # lobby "Admit" controls, tried in order
    host_controls: str  # opens the host panel (only the host sees it)
    access_open: str  # "Meeting access type: Open" radio — people join without knocking
    panel_close: str
    allowed_hosts: tuple[str, ...]


MEET = SelectorProfile(
    name="meet",
    join_buttons=('button:has-text("Join now")', 'button:has-text("Ask to join")', 'button:has-text("Switch here")'),
    dismiss_buttons=('button:has-text("Got it")', 'button:has-text("Dismiss")', 'button:has-text("Continue without")'),
    camera_off='[role="button"][aria-label*="Turn off camera"]',
    in_call='[aria-label*="Leave call"]',
    leave='[aria-label*="Leave call"]',
    tile="[data-participant-id]",
    tile_id_attr="data-participant-id",
    tile_name="[data-self-name], [jsname] span",  # CALIBRATE
    tile_speaking='[data-audio-level]:not([data-audio-level="0"])',  # CALIBRATE: active-speaker indicator
    tile_self="[data-self-name]",  # CALIBRATE
    tile_presenting='[aria-label*="presenting"]',  # CALIBRATE
    presentation_tile='[data-layout="presentation"], [aria-label*="presentation"]',  # CALIBRATE
    presentation_video="[data-participant-id] video",
    presenter_name="",
    chat_open='[aria-label*="Chat with everyone"]',
    chat_input='textarea[aria-label*="Send a message"]',
    admit_buttons=(  # CALIBRATE: knock toast ("Admit" / "View all"), People panel and its confirm dialog
        '[role="dialog"] button:has-text("Admit all")',
        'button:has-text("Admit all")',
        'button:has-text("Admit")',
        '[role="button"]:has-text("Admit")',
        'button:has-text("View all")',
    ),
    host_controls='button[aria-label="Host controls"]',  # verified 2026-11-28
    access_open='input[type="radio"][name="accessType"][value="1"]',  # verified 2026-11-28 ("Open"; "2" = Trusted)
    panel_close='[aria-label="Close"]',
    allowed_hosts=("meet.google.com",),
)

FAKE = SelectorProfile(
    name="fake",
    join_buttons=("#join",),
    dismiss_buttons=("#dismiss",),
    camera_off="#camera-off",
    in_call="#in-call",
    leave="#leave",
    tile=".tile[data-participant-id]",
    tile_id_attr="data-participant-id",
    tile_name=".name",
    tile_speaking='[data-speaking="true"]',
    tile_self='[data-self="true"]',
    tile_presenting='[data-presenting="true"]',
    presentation_tile="#presentation-tile",
    presentation_video="#presentation-tile video",
    presenter_name="#presenter",
    chat_open="#chat-toggle",
    chat_input="#chat-input",
    admit_buttons=(".lobby .admit",),
    host_controls="#host-controls",
    access_open='input[name="accessType"][value="open"]',
    panel_close="#host-close",
    allowed_hosts=("127.0.0.1", "localhost"),
)

PROFILES = {"meet": MEET, "fake": FAKE}
