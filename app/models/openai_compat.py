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
        api_key: str = "",
        model: str,
        benchmark_token: str = "",
        timeout_seconds: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.benchmark_token = benchmark_token
        self.model = model
        self.timeout_seconds = timeout_seconds

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.benchmark_token:
            # Hosted sidecars accept the attempt token on every call.
            headers["BENCHMARK_TOKEN"] = self.benchmark_token
        return headers

    def _endpoints(self) -> list[str]:
        endpoints = [f"{self.base_url}/chat/completions"]
        # Hosted sidecars sometimes expose /chat/completions without the /v1
        # prefix.  Try it only when the configured base ends in /v1.
        if self.base_url.endswith("/v1"):
            endpoints.append(f"{self.base_url[:-3]}/chat/completions")
        return endpoints

    def _post(self, payload: dict[str, Any], timeout_seconds: float) -> httpx.Response:
        timeout = min(self.timeout_seconds, max(0.2, timeout_seconds))
        endpoints = self._endpoints()
        response: httpx.Response | None = None
        for index, endpoint in enumerate(endpoints):
            response = httpx.post(
                endpoint,
                headers=self._headers(),
                json=payload,
                timeout=timeout,
            )
            if response.status_code == 404 and index + 1 < len(endpoints):
                continue
            if response.status_code == 200:
                self.base_url = endpoint.rsplit("/chat/completions", 1)[0]
                return response
            break
        assert response is not None
        # Some OpenAI-compatible providers reject response_format. Retry
        # once without it rather than failing the turn.
        if response.status_code in {400, 422} and "response_format" in payload:
            fallback = {key: value for key, value in payload.items() if key != "response_format"}
            for index, endpoint in enumerate(endpoints):
                retry = httpx.post(
                    endpoint,
                    headers=self._headers(),
                    json=fallback,
                    timeout=timeout,
                )
                if retry.status_code == 404 and index + 1 < len(endpoints):
                    continue
                if retry.status_code == 200:
                    self.base_url = endpoint.rsplit("/chat/completions", 1)[0]
                retry.raise_for_status()
                return retry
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