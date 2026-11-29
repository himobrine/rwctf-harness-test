from __future__ import annotations

import json
from typing import Any

import httpx

from app.agent.prompts import build_messages
from app.core.errors import ModelError
from app.models.base import Decision, ModelRequest


class OpenAICompatModel:
    """Minimal OpenAI-compatible chat completions client."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds

    def _post(self, payload: dict[str, Any], timeout_seconds: float) -> httpx.Response:
        timeout = min(self.timeout_seconds, max(0.2, timeout_seconds))
        response = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
        # Some OpenAI-compatible providers reject response_format. Retry
        # once without it rather than failing the turn.
        if response.status_code in {400, 422} and "response_format" in payload:
            fallback = {key: value for key, value in payload.items() if key != "response_format"}
            response = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=fallback,
                timeout=timeout,
            )
        response.raise_for_status()
        return response

    @staticmethod
    def _load_json(content: str) -> dict[str, Any]:
        text = content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start == -1 or end <= start:
                raise
            data = json.loads(text[start:end + 1])
        if not isinstance(data, dict):
            raise ValueError("model response is not a JSON object")
        return data

    def decide(self, request: ModelRequest) -> Decision:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": build_messages(request),
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        try:
            response = self._post(payload, request.timeout_seconds)
            body = response.json()
            content = body["choices"][0]["message"]["content"]
            data = self._load_json(content)
            decision = Decision.from_dict(data)
            usage = body.get("usage") or {}
            decision.tokens_in = int(usage.get("prompt_tokens") or 0)
            decision.tokens_out = int(usage.get("completion_tokens") or 0)
            return decision
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelError(f"model call failed: {exc}") from exc