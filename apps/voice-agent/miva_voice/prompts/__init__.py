"""Versioned prompts live next to this file as *.md. Never inline prompts in code.
A `<name>.local.md` prompt is local only (gitignored): e.g. a call cue's voice."""

from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).parent
PROMPTS_DIR = _DIR


@lru_cache
def load_prompt(name: str) -> str:
    return (_DIR / f"{name}.md").read_text()
