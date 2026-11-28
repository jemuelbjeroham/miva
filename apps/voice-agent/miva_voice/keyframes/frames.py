from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from PIL import Image


@dataclass(slots=True)
class Frame:
    image: Image.Image
    ts: datetime
    presenter: str | None = None
