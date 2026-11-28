"""google-genai client factory (Vertex via ADC, or Gemini API key). Model IDs come from miva_config only."""

from __future__ import annotations

from functools import lru_cache

from google import genai
from miva_config import Settings


@lru_cache
def _client(vertex: bool, project: str, location: str, api_key: str | None) -> genai.Client:
    if vertex:
        return genai.Client(vertexai=True, project=project, location=location)
    return genai.Client(api_key=api_key)


def genai_client(cfg: Settings) -> genai.Client:
    key = cfg.google_api_key.get_secret_value() if cfg.google_api_key else None
    return _client(cfg.google_genai_use_vertexai, cfg.google_cloud_project, cfg.google_cloud_location, key)
