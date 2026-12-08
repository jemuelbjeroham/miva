"""Run miva-wss: python -m miva_voice.phone (its own container; PORT, default phone_audio.port)."""

from __future__ import annotations

import os

import uvicorn
from miva_config import settings
from miva_observability import Observability

from .application import build_app


def main() -> None:
    cfg = settings()
    with Observability("miva-wss", cfg):
        port = int(os.environ.get("PORT", cfg.phone_audio.port))
        uvicorn.run(build_app(cfg), host=cfg.phone_audio.bind_host, port=port, log_config=None)


if __name__ == "__main__":
    main()
