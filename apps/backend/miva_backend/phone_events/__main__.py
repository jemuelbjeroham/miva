"""python -m miva_backend.phone_events: the listener on phone_listener.bind_host:port (compose: :8080 inside)."""

import os

import uvicorn
from miva_config import settings

from .main import create_app

if __name__ == "__main__":
    pl = settings().phone_listener
    uvicorn.run(
        create_app(), host=pl.bind_host, port=int(os.environ.get("PORT", pl.port)), log_level="info", access_log=False
    )
