"""The SRE console's phone controls: the paired phone's Bluetooth link and MIVA's auto-answer switch.

- Bluetooth (status, connect, disconnect): the MCP server's internal route `POST /internal/phone/controls` (bearer
  MCP_INTERNAL_TOKEN), which runs the phone tool's function for a person, audited with who pressed it. Not an MCP
  tool call: the person pressing the button is the approval, and no model can reach the route.
- Auto-answer: miva-wss (`/phone/controls/auto-answer`, bearer PHONE_AUDIO_TOKEN), which keeps the switch.
Who acted comes from the console session, never a request body. A part that cannot be reached is None, with why.
A pooled connection the other side already closed (e.g. miva-wss restarted) fails once with a protocol error: each
request is retried once on a fresh connection (every request here is safe to repeat: a status read or "set to X").
"""

from __future__ import annotations

import asyncio
from typing import Literal

import httpx
from miva_config import Settings
from miva_contracts import ActionResult
from miva_contracts.call_audio import AUTO_ANSWER_PATH, AutoAnswerChange, AutoAnswerState
from miva_contracts.console import PhoneAutoAnswer, PhoneBluetooth, PhoneControls
from miva_contracts.phone import PhoneControlRequest
from miva_observability import get_logger

log = get_logger(__name__)
TOOLS = {"connect": "connect_bluetooth", "disconnect": "disconnect_bluetooth"}
STALE = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)  # a dead keep-alive connection: retry once


async def _send(client: httpx.AsyncClient, method: str, path: str, *, json: dict | None = None,
                what: str) -> httpx.Response:  # fmt: skip
    try:
        return await client.request(method, path, json=json)
    except STALE as e:
        log.info("phone controls: stale connection, retrying once", extra={"to": what, "error": type(e).__name__})
        try:
            return await client.request(method, path, json=json)
        except httpx.HTTPError as e2:
            log.warning("phone controls: unreachable", extra={"to": what, "error": type(e2).__name__})
            raise
    except httpx.HTTPError as e:
        log.warning("phone controls: unreachable", extra={"to": what, "error": type(e).__name__})
        raise


class PhoneControlsDesk:
    def __init__(self, cfg: Settings, mcp: httpx.AsyncClient | None = None,
                 wss: httpx.AsyncClient | None = None) -> None:  # fmt: skip
        itok = cfg.mcp_internal_token.get_secret_value() if cfg.mcp_internal_token else None
        atok = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else None
        # connect waits for the phone's telephony on the edge (phone_edge.connect_wait_s): allow the edge's timeout
        self._mcp = mcp or httpx.AsyncClient(base_url=cfg.mcp_url, timeout=cfg.phone_edge.client_timeout_s + 5,
                                             headers={"Authorization": f"Bearer {itok}"} if itok else {})  # fmt: skip
        self._wss = wss or httpx.AsyncClient(base_url=cfg.phone_audio.wss_url, timeout=5,
                                             headers={"Authorization": f"Bearer {atok}"} if atok else {})  # fmt: skip

    async def _tool(self, tool: str, by: str) -> ActionResult:
        req = PhoneControlRequest.model_validate({"tool": tool, "by": by})
        try:
            r = await _send(self._mcp, "POST", "/internal/phone/controls", json=req.model_dump(), what="mcp")
        except httpx.HTTPError as e:
            return ActionResult(ok=False, tool=tool, error=f"the MCP server is unreachable ({type(e).__name__})")
        if r.status_code >= 400:
            return ActionResult(ok=False, tool=tool, error=f"the MCP server refused ({r.status_code})")
        return ActionResult.model_validate(r.json())

    async def _bluetooth(self, by: str) -> tuple[PhoneBluetooth | None, str | None]:
        res = await self._tool("phone_status", by)
        if not res.ok or not isinstance(res.output, dict) or not isinstance(res.output.get("bluetooth"), dict):
            return None, res.error or "the phone edge gave no status"
        return PhoneBluetooth.model_validate(res.output["bluetooth"]), None

    async def _auto_answer(self, change: AutoAnswerChange | None = None) -> tuple[PhoneAutoAnswer | None, str | None]:
        try:
            r = await _send(self._wss, "POST" if change is not None else "GET", AUTO_ANSWER_PATH,
                            json=change.model_dump() if change is not None else None, what="miva-wss")  # fmt: skip
        except httpx.HTTPError as e:
            return None, f"miva-wss is unreachable ({type(e).__name__})"
        if r.status_code >= 400:
            return None, f"miva-wss refused ({r.status_code})"
        st = AutoAnswerState.model_validate(r.json())
        return PhoneAutoAnswer(enabled=st.enabled, by=st.by, at=st.at), None

    async def state(self, by: str, detail: str | None = None) -> PhoneControls:
        (bt, bt_err), (aa, aa_err) = await asyncio.gather(self._bluetooth(by), self._auto_answer())
        return PhoneControls(bluetooth=bt, bluetooth_error=bt_err, auto_answer=aa, auto_answer_error=aa_err,
                             detail=detail)  # fmt: skip

    async def bluetooth(self, action: Literal["connect", "disconnect"], by: str) -> PhoneControls:
        res = await self._tool(TOOLS[action], by)
        log.info("phone bluetooth control", extra={"action": action, "by": by, "ok": res.ok, "error": res.error})
        detail = ("connected" if action == "connect" else "disconnected") if res.ok else f"{action} failed: {res.error}"
        return await self.state(by, detail)

    async def set_auto_answer(self, enabled: bool, by: str) -> PhoneControls:
        aa, err = await self._auto_answer(AutoAnswerChange(enabled=enabled, by=by))
        (bt, bt_err) = await self._bluetooth(by)
        detail = f"auto-answer {'on' if enabled else 'off'}" if aa is not None else None
        return PhoneControls(bluetooth=bt, bluetooth_error=bt_err, auto_answer=aa, auto_answer_error=err,
                             detail=detail)  # fmt: skip

    async def aclose(self) -> None:
        await asyncio.gather(self._mcp.aclose(), self._wss.aclose())
