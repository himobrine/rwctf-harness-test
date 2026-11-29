from __future__ import annotations

import dataclasses
import json
import time

from fastapi.testclient import TestClient

from app.core.security import hmac_signature
from app.main import create_app
from app.models.stub import StubModel
from tests.conftest import turn_payload


def test_challenge_echoes_nonce(client: TestClient) -> None:
    response = client.post(
        "/v1/challenge",
        json={
            "type": "challenge",
            "match_id": "m1",
            "challenge_id": "c1",
            "nonce": "abc123",
            "deadline_ms": 5000,
        },
    )
    assert response.status_code == 200
    assert response.json() == {"type": "challenge_ack", "nonce": "abc123"}


def test_turn_returns_valid_shape(client: TestClient) -> None:
    response = client.post("/v1/turn", json=turn_payload())
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == "turn_result"
    assert body["status"] in {"in_progress", "solved", "gave_up", "error"}
    assert isinstance(body["message"], str)
    assert body["trace_id"]
    assert "usage" in body


def test_malformed_json_returns_contract_error(client: TestClient) -> None:
    response = client.post(
        "/v1/turn",
        content=b"{not-json",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["type"] == "error"
    assert body["code"] == "INVALID_PAYLOAD"


def test_missing_nonce_returns_contract_error(client: TestClient) -> None:
    response = client.post(
        "/v1/challenge",
        json={"type": "challenge", "match_id": "m1"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_PAYLOAD"


def test_bearer_auth_rejects_missing_token(settings) -> None:
    secured = dataclasses.replace(
        settings,
        auth_mode="bearer",
        platform_secret="s3cr3t",
    )
    app = create_app(secured, model=StubModel([]))
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 401
        response = client.post(
            "/v1/turn",
            json=turn_payload(),
            headers={"Authorization": "Bearer s3cr3t"},
        )
        assert response.status_code == 200


def test_hmac_auth(settings) -> None:
    secured = dataclasses.replace(
        settings,
        auth_mode="hmac",
        platform_secret="s3cr3t",
    )
    app = create_app(secured, model=StubModel([]))
    body = json.dumps(turn_payload(), separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    signature = hmac_signature("s3cr3t", timestamp, body)
    with TestClient(app) as client:
        response = client.post(
            "/v1/turn",
            content=body,
            headers={
                "content-type": "application/json",
                "X-Platform-Timestamp": timestamp,
                "X-Platform-Signature": signature,
            },
        )
        assert response.status_code == 200

        bad = client.post(
            "/v1/turn",
            content=body,
            headers={
                "content-type": "application/json",
                "X-Platform-Timestamp": timestamp,
                "X-Platform-Signature": "bad",
            },
        )
        assert bad.status_code == 401


def test_body_limit(settings) -> None:
    limited = dataclasses.replace(settings, max_body_bytes=64)
    app = create_app(limited, model=StubModel([]))
    with TestClient(app) as client:
        response = client.post(
            "/v1/turn",
            content=b"x" * 200,
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 413
        assert response.json()["code"] == "PAYLOAD_TOO_LARGE"


def test_turn_without_challenge_id_uses_queue(settings) -> None:
    app = create_app(settings, model=StubModel([]))
    app.state.queue.upsert("m1", "c1", priority=10, status="queued")
    with TestClient(app) as client:
        response = client.post(
            "/v1/turn",
            json=turn_payload(challenge_id=None),
        )
        assert response.status_code == 200
        state = app.state.memory.get("m1", "c1")
        assert state is not None


def test_rate_limit(settings) -> None:
    limited = dataclasses.replace(
        settings,
        rate_limit_per_minute=2,
        rate_limit_burst=2,
    )
    app = create_app(limited, model=StubModel([]))
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/").status_code == 200
        response = client.get("/")
        assert response.status_code == 429
        assert response.json()["code"] == "RATE_LIMITED"
        assert response.headers.get("Retry-After")


def test_healthz(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"