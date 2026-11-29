from __future__ import annotations

import dataclasses

from fastapi.testclient import TestClient

from app.core.metrics import Metrics
from app.main import create_app
from app.models.stub import StubModel
from tests.conftest import turn_payload


def test_metrics_render_and_endpoint(settings) -> None:
    app = create_app(settings, model=StubModel([]))
    with TestClient(app) as client:
        client.post("/v1/turn", json=turn_payload())
        response = client.get("/metrics")
        assert response.status_code == 200
        text = response.text
        assert "agent_requests_total" in text
        assert "agent_turns_total" in text
        assert "agent_tool_calls_total" in text or "agent_turns_total" in text


def test_metrics_token(settings) -> None:
    secured = dataclasses.replace(settings, metrics_token="metrics-secret")
    app = create_app(secured, model=StubModel([]))
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 401
        response = client.get(
            "/metrics",
            headers={"Authorization": "Bearer metrics-secret"},
        )
        assert response.status_code == 200


def test_metrics_disabled(settings) -> None:
    disabled = dataclasses.replace(settings, metrics_enabled=False)
    app = create_app(disabled, model=StubModel([]))
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 404


def test_metrics_quantiles() -> None:
    metrics = Metrics()
    for value in range(1, 101):
        metrics.observe("latency", value, op="test")
    text = metrics.render_prometheus()
    assert 'agent_latency_ms{op="test",quantile="0.95"}' in text
    assert "agent_latency_ms_count" in text