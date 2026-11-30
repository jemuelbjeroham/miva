"""Adapters against the broadcast simulator over HTTP (simulated estate only; never a real system).

`SimulatorEstate` implements `PodControl`: pod status (GET /pods) and pod restart (POST /pods/restart).
"""

from __future__ import annotations

import httpx
from miva_config import Settings
from miva_observability import get_logger

log = get_logger(__name__)


class SimulatorEstate:
    def __init__(self, cfg: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._client = client or httpx.AsyncClient(base_url=cfg.simulator_url, timeout=cfg.tools.web_timeout_s)

    async def _call(self, method: str, path: str, **kw) -> dict | list:
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            log.warning("simulator unreachable", extra={"path": path, "error": type(e).__name__})
            raise RuntimeError(f"the simulated estate is unreachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            log.warning("simulator refused", extra={"path": path, "status": r.status_code})
            raise RuntimeError(f"simulator {r.status_code}: {r.text[:200]}")
        return r.json()

    async def pod_status(self, channel: str | None, system: str | None) -> dict:
        params = {k: v for k, v in {"channel": channel, "system": system}.items() if v}
        pods = await self._call("GET", "/pods", params=params)
        log.info("pod status read", extra={"channel": channel, "system": system, "pods": len(pods)})
        return {"pods": pods}

    async def restart_pod(self, channel: str, system: str) -> dict:
        out = await self._call("POST", "/pods/restart", params={"channel": channel, "system": system})
        log.info("pods restarted (simulated)", extra={"channel": channel, "system": system})
        return out  # type: ignore[return-value]

    async def aclose(self) -> None:
        await self._client.aclose()
