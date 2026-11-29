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
    # Inside a tile: an audio-level indicator whose class/attribute churns while that participant is audible.
    # A tile counts as speaking for `speaking_hold_ms` after its last change (complements `tile_speaking`).
    tile_speaking_activity: str = ""
    speaking_hold_ms: int = 600
    # Chat panel (read). A message carries the id; its group carries the header (sender + time).
    chat_message: str = ""
    chat_message_text: str = ""
    chat_group: str = ""
    chat_group_header: str = ""
    chat_time: str = ""
    # People panel -> "Add people" dialog -> email -> result -> "Send email".
    people_open: str = ""
    add_people: str = ""
    invite_input: str = ""
    invite_result: str = ""
    invite_send: str = ""
    # Shown to the host after "Leave call" when others are still in the call; tried in order.
    end_for_all: tuple[str, ...] = ()


MEET = SelectorProfile(
    name="meet",
    join_buttons=('button:has-text("Join now")', 'button:has-text("Ask to join")', 'button:has-text("Switch here")'),
    dismiss_buttons=('button:has-text("Got it")', 'button:has-text("Dismiss")', 'button:has-text("Continue without")'),
    camera_off='[role="button"][aria-label*="Turn off camera"]',
    in_call='[aria-label*="Leave call"]',
    leave='[aria-label*="Leave call"]',
    tile="[data-participant-id]",
    tile_id_attr="data-participant-id",
    tile_name="span.notranslate",  # verified 2026-11-29 (display name)
    tile_speaking="",  # no static "speaking" marker; see tile_speaking_activity
    tile_self='[aria-label="Backgrounds and effects"], [aria-label="Reframe"]',  # verified 2026-11-29 (English UI)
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
    tile_speaking_activity='[jsname="QgSmzd"]',  # verified 2026-11-29: level indicator, classes churn while audible
    # verified 2026-11-29 on the bot's own messages; another sender's name in the header is CALIBRATE
    chat_message="div[data-message-id]",
    chat_message_text='[jsname="dTKtvb"]',
    chat_group='[jsname="Ypafjf"]',
    chat_group_header=".HNucUd",  # CALIBRATE: sender name for other people's messages
    chat_time='[jsname="biJjHb"]',
    people_open='[jsname="ocqpFe"]',  # verified 2026-11-29: participant-count badge opens the People panel
    add_people='button:has-text("Add people")',  # verified 2026-11-29
    invite_input='input[aria-label="Enter name or email"]',  # verified 2026-11-29
    invite_result='[role="dialog"] li',  # verified 2026-11-29: one result per typed address
    invite_send='[role="dialog"] button:has-text("Send email")',  # verified 2026-11-29
    end_for_all=(  # CALIBRATE: only appears with others in the call (alone, "Leave call" just leaves)
        'button:has-text("End the call for everyone")',
        'button:has-text("End call for everyone")',
        '[role="dialog"] button:has-text("End call")',
    ),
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
    tile_speaking_activity=".level",
    chat_message="#chat-log [data-message-id]",
    chat_message_text=".text",
    chat_group="#chat-log li",
    chat_group_header=".header",
    chat_time=".time",
    people_open="#people-toggle",
    add_people="#add-people",
    invite_input="#invite-input",
    invite_result="#invite-results li",
    invite_send="#invite-send",
    end_for_all=("#end-for-all",),
)

PROFILES = {"meet": MEET, "fake": FAKE}
