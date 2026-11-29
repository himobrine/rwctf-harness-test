from __future__ import annotations

import dataclasses

import httpx

from app.config import Settings
from app.core.state import AgentState
from app.models.base import Decision, ModelRequest
from app.models.openai_compat import OpenAICompatModel
from app.models.router import ModelRouter


class FakeModel:
    def __init__(self, name: str):
        self.name = name

    def decide(self, request: ModelRequest) -> Decision:
        return Decision(action="give_up", reason=self.name)


def _request(*, remaining_ms: int = 60_000, steps: int = 0) -> ModelRequest:
    return ModelRequest(
        challenge={},
        state=AgentState(
            match_id="m1",
            challenge_id="c1",
            steps_used=steps,
        ),
        observations=[],
        tools=[],
        workspace_files=[],
        remaining_ms=remaining_ms,
    )


def test_router_selects_fast_model_when_time_is_short() -> None:
    router = ModelRouter(Settings())
    router.default = FakeModel("default")
    router.fast = FakeModel("fast")
    router.strong = FakeModel("strong")
    decision = router.decide(_request(remaining_ms=1000))
    assert decision.reason == "fast"


def test_router_selects_strong_model_after_steps() -> None:
    router = ModelRouter(Settings())
    router.default = FakeModel("default")
    router.fast = FakeModel("fast")
    router.strong = FakeModel("strong")
    decision = router.decide(_request(remaining_ms=60_000, steps=20))
    assert decision.reason == "strong"


def test_router_can_be_disabled() -> None:
    settings = dataclasses.replace(Settings(), routing_enabled=False)
    router = ModelRouter(settings)
    router.default = FakeModel("default")
    router.fast = FakeModel("fast")
    decision = router.decide(_request(remaining_ms=1000))
    assert decision.reason == "default"


def test_openai_client_retries_without_response_format(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_post(url, headers, json, timeout):
        calls.append(json)
        request = httpx.Request("POST", url)
        if len(calls) == 1:
            return httpx.Response(400, request=request)
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"action":"give_up","reason":"ok"}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    monkeypatch.setattr("app.models.openai_compat.httpx.post", fake_post)
    model = OpenAICompatModel(
        base_url="http://model.local/v1",
        api_key="secret",
        model="test-model",
    )
    decision = model.decide(_request(remaining_ms=10_000))
    assert decision.action == "give_up"
    assert decision.reason == "ok"
    assert decision.tokens_in == 3
    assert decision.tokens_out == 2
    assert len(calls) == 2
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]