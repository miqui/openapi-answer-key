"""The Jev client. Kept in one small module because the API is young and may change.

Jev (TypeSafe AI) is a decision model, not a chat model. It takes application
state plus typed questions and returns one typed answer per question. It does
not work with the chat completions endpoint or with chat SDKs.

This client asks only `noul` questions. A noul answer is the probability,
from 0 to 1, that the statement is true.

Which endpoint. OpenRouter serves Jev on two routes that take the same request
and return the same response:

    POST /api/v1/systemone       versioned. Used here.
    POST /api/alpha/decisions    documented as "Alpha: the shape may change".

To switch, change JEV_URL. Nothing else in the project knows the route.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

JEV_URL = "https://openrouter.ai/api/v1/systemone"


class JevError(RuntimeError):
    """Jev could not be reached or rejected the request. The questions stay unanswered."""


class Jev:
    def __init__(self, api_key: str, model: str, http: httpx.AsyncClient, attempts: int = 3):
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self.model = model
        self._http = http
        self._attempts = attempts

    async def ask(self, state: Any, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """Ask every question about `state` in one request.

        `questions` maps a key to {"instructions": ..., "criteria": {"true": ..., "false": ...}}.
        Returns {"model": the model ID the API reports, "answers": {key: probability or None}}.

        An answer is None when Jev refused the question, left it out, or returned
        something that is not a probability. None means "not answered". It never
        means yes and it never means no.
        """
        payload = {
            "model": self.model,
            "state": state,
            "questions": {key: {"type": "noul", **question} for key, question in questions.items()},
        }
        body = await self._post(payload)
        answers: dict[str, float | None] = {}
        for key in questions:
            answer = (body.get("answers") or {}).get(key) or {}
            probability = answer.get("noul") if answer.get("type") == "noul" else None
            valid = isinstance(probability, (int, float)) and not isinstance(probability, bool) and 0 <= probability <= 1
            answers[key] = float(probability) if valid else None
        return {"model": body.get("model", self.model), "answers": answers}

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        problem = "no attempt was made"
        for attempt in range(self._attempts):
            if attempt:
                await asyncio.sleep(2**attempt)  # 2s, then 4s
            try:
                response = await self._http.post(JEV_URL, headers=self._headers, json=payload, timeout=60)
            except httpx.HTTPError as error:
                problem = f"network error: {type(error).__name__}"
                continue
            if response.status_code == 429 or response.status_code >= 500:
                problem = f"HTTP {response.status_code}"
                continue
            body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            if response.status_code != 200 or "answers" not in body:
                detail = (body.get("error") or {}).get("message") or response.text[:300]
                raise JevError(f"Jev answered HTTP {response.status_code}: {detail}")
            return body
        raise JevError(f"Jev failed after {self._attempts} attempts ({problem}).")
