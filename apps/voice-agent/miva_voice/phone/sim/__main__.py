"""Run the phone simulator: python -m miva_voice.phone.sim (compose profile `sim`; PORT, default 8075)."""

from __future__ import annotations

import os

import uvicorn
from miva_config import settings

from .app import create_app

if __name__ == "__main__":
    uvicorn.run(create_app(settings()), host="0.0.0.0", port=int(os.environ.get("PORT", "8075")), log_config=None)
