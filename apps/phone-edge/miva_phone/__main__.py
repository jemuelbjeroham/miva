"""python -m miva_phone: serve miva_phone on phone_edge.bind_host:port (the systemd unit runs this)."""

from __future__ import annotations

import uvicorn
from miva_config import settings


def main() -> None:
    pe = settings().phone_edge
    uvicorn.run("miva_phone.main:app", host=pe.bind_host, port=pe.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
