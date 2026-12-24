"""The per-call part of the caller agent's instructions, built in code (appended to prompts/phone_call.md), and the
lines MIVA is told to say at fixed moments. Used by miva-wss and by the phone_caller eval (same text both places).

Everything inside a call note comes from code or from the owner's console, never from the caller. Past-call memories
are summaries MIVA wrote itself; they are only to be used when the caller brings that conversation up.
"""

from __future__ import annotations

from miva_contracts.call_audio import CallAudioHello, CallBrief

from .store import CallMemory, when

NOTE = "[MIVA system]"  # a note from MIVA's own code: the caller's audio can never produce one


def call_instructions(hello: CallAudioHello, owner: str, brief: CallBrief | None, memories: list[CallMemory],
                      party: str) -> str:  # fmt: skip
    lines = ["THIS CALL", f"- You are answering for {owner}." if hello.direction == "incoming" else
             f"- You are calling on behalf of {owner}."]  # fmt: skip
    lines.append(f"- The other person: {party}.")
    if hello.direction == "outgoing":
        if brief is not None and brief.message:
            lines.append(f'- Why you are calling, in {owner}\'s words (deliver this): "{brief.message}"')
        else:
            lines.append(f"- No message was given for this call: say you are calling for {owner}, ask them to "
                         f"expect {owner}'s call back, and end the call politely.")  # fmt: skip
    else:
        lines.append(
            f"- If the caller wants to speak to {owner}: ask them to hold on for a moment, then call "
            f"ask_owner. Wait for the {NOTE} note with {owner}'s answer before saying anything about it."
        )
    if memories:
        lines.append("")
        lines.append("PAST CALLS WITH THIS PERSON (your own notes; do NOT mention them or bring them up yourself; "
                     "use them only if the caller refers to an earlier conversation)")  # fmt: skip
        lines += [f"- {when(m.at)} ({m.direction}): {m.summary}" for m in memories]
    return "\n".join(lines)


def opening(hello: CallAudioHello, owner: str) -> str:
    if hello.direction == "incoming":
        return f'{NOTE} The call is connected. Say only: "Hello?" Then stop and let the caller talk.'
    return f'{NOTE} The call is connected. Say only: "Hello?" Then stop and wait for them to answer.'


GOODBYE = f'{NOTE} The call is ending. Say only: "Thank you, goodbye!"'
AUDIBLE = f'{NOTE} You have not heard the other person for a while. Say only: "Am I audible?" Then wait.'
TALK_OVER = (
    f'{NOTE} The other person keeps talking (maybe "hello? hello?"): they may not be hearing you. Cut in now, '
    'clearly: "Hello, am I audible?" Then, as soon as they answer, carry on the conversation from where it was (if '
    "you had not given your message yet, give it now)."
)
OWNER_TAKES = (f"{NOTE} {{owner}} will take this call on their own phone in a moment. Tell the caller "
               "{owner} will be with them shortly and ask them to stay on the line. Then wait quietly: do not end "
               "the call. If they speak while waiting, reassure them briefly that {owner} is coming.")  # fmt: skip
OWNER_LATE = (f"{NOTE} {{owner}} has not picked up yet. Apologise for the wait, tell the caller {{owner}} seems to be "
              "held up, and offer to take a message.")  # fmt: skip
OWNER_BUSY = (f"{NOTE} {{owner}} is busy and cannot take the call now. Tell the caller politely that {{owner}} is "
              "currently unavailable, and offer to take a message.")  # fmt: skip


def cue_instructions(hello: CallAudioHello, brief: CallBrief | None, party: str) -> str:
    """THIS CALL for a call cue's voice (its own prompt, local): only what code knows about the call."""
    lines = ["THIS CALL", f"- The other side: {party}.", f"- Direction: {hello.direction}."]
    if brief is not None and brief.message:
        lines.append(f'- Notes for this call, from the owner: "{brief.message}"')
    return "\n".join(lines)


def cue_opening(text: str | None) -> str:
    return f"{NOTE} " + (text or 'The call is connected. Say only: "Hello?" Then stop and wait for them to answer.')
