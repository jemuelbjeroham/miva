"""Thin async client for Jev (TypeSafe System One): typed questions over application state, calibrated answers.

POST {typesafe_api_base}/v1/systemone  {"model", "state", "questions"} -> {"model", "answers", "usage"}
Docs: https://docs.typesafe.ai/go/api.md. A failed call raises `JevError`, so callers never read a failure as
an answer (e.g. as "no"). 429 / 529 / 5xx are retried with backoff.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx
from miva_observability import get_logger
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential

log = get_logger(__name__)


class JevError(RuntimeError):
    pass


@dataclass
class JevAnswers:
    model: str
    answers: dict[str, dict[str, Any]]

    def noul(self, qid: str) -> float:
        a = self.answers.get(qid)
        if not a or a.get("type") != "noul" or not isinstance(a.get("noul"), int | float):
            raise JevError(f"missing noul answer '{qid}'")
        return float(a["noul"])

    def choice(self, qid: str) -> tuple[str, dict[str, float]]:
        """The chosen option and the probability of every option."""
        a = self.answers.get(qid)
        if not a or a.get("type") != "choice" or not isinstance(a.get("choice"), str):
            raise JevError(f"missing choice answer '{qid}'")
        probs = a.get("probabilities")
        if not isinstance(probs, dict) or not all(isinstance(v, int | float) for v in probs.values()):
            raise JevError(f"choice answer '{qid}' has no probabilities")
        return a["choice"], {str(k): float(v) for k, v in probs.items()}


def noul(instructions: str, true: str, false: str) -> dict:
    return {"type": "noul", "instructions": instructions, "criteria": {"true": true, "false": false}}


def choice(instructions: str, options: dict[str, str]) -> dict:
    """A Choice question: option name -> what it means (both are sent to the model)."""
    return {"type": "choice", "instructions": instructions, "criteria": options}


def _retryable(e: BaseException) -> bool:
    if isinstance(e, httpx.HTTPStatusError):
        return e.response.status_code in (429, 529) or e.response.status_code >= 500
    return isinstance(e, httpx.TransportError)


class JevClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.typesafe.ai",
        model: str = "jev-1.14.0",
        timeout_s: float = 8.0,
        client: httpx.AsyncClient | None = None,
        attempts: int = 3,
    ) -> None:
        self.model, self.attempts = model, attempts
        self.url = f"{base_url.rstrip('/')}/v1/systemone"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self.http = client or httpx.AsyncClient(timeout=timeout_s)

    async def ask(self, state: dict[str, Any], questions: dict[str, dict]) -> JevAnswers:
        body = {"model": self.model, "state": state, "questions": questions}
        started = time.perf_counter()
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.attempts),
                wait=wait_exponential(multiplier=0.3, max=3),
                retry=retry_if_exception(_retryable),
                reraise=True,
            ):
                with attempt:
                    r = await self.http.post(self.url, json=body, headers=self._headers)
                    r.raise_for_status()
        except httpx.HTTPStatusError as e:
            log.warning("jev failed", extra={"status": e.response.status_code, "questions": len(questions)})
            raise JevError(f"Jev HTTP {e.response.status_code}: {e.response.text[:200]}") from e
        except httpx.HTTPError as e:
            log.warning("jev unreachable", extra={"error": type(e).__name__})
            raise JevError(f"Jev unreachable: {type(e).__name__}") from e
        data = r.json()
        if not isinstance(data.get("answers"), dict):
            raise JevError("Jev reply has no answers")
        log.info(
            "jev answered",
            extra={
                "model": data.get("model"),
                "questions": len(questions),
                "usage": data.get("usage"),
                "ms": round((time.perf_counter() - started) * 1000),
            },
        )
        return JevAnswers(model=str(data.get("model", self.model)), answers=data["answers"])

    async def aclose(self) -> None:
        await self.http.aclose()
