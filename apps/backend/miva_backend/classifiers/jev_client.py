"""Thin client for Jev (TypeSafe AI). Jev returns typed, calibrated decisions, not text.

Used ONLY by the severity and router agents. Check TypeSafe's docs/SDK for the exact request shape.
Wrap calls with retries (tenacity) and a timeout; on failure return None so callers fall back.
"""

from miva_contracts import Classification


class JevClient:
    def __init__(self, api_key: str, base_url: str) -> None:
        self.api_key, self.base_url = api_key, base_url

    async def choose(self, question: str, options: list[str], context: dict) -> Classification | None:
        # TODO(day3): call Jev "Choice" and map the response to Classification(label, confidence, model="jev")
        raise NotImplementedError
