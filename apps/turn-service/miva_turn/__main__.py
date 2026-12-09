"""Run miva-turn: python -m miva_turn (its own container; PORT, default turn.port). Composition root: the ONNX models
from turn.model_dir, one TurnDetector per call."""

from __future__ import annotations

import os

import uvicorn
from miva_config import settings
from miva_observability import Observability

from .detector import TurnDetector
from .models import Models
from .server import create_app


def main() -> None:
    cfg = settings()
    with Observability("miva-turn", cfg):
        models = Models(cfg.turn.model_dir)
        app = create_app(cfg, lambda: TurnDetector(models.stream(), models.turn, cfg.turn))
        uvicorn.run(app, host=cfg.turn.bind_host, port=int(os.environ.get("PORT", cfg.turn.port)), log_config=None)


if __name__ == "__main__":
    main()
