from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models.stub import StubModel

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        tools_config=ROOT / "tools.yaml",
        auth_mode="none",
        max_steps_per_turn=5,
        max_steps_per_challenge=30,
        no_progress_limit=3,
        min_step_ms=100,
        idempotency_ttl_seconds=3600,
    )


@pytest.fixture
def client(settings: Settings) -> TestClient:
    app = create_app(settings, model=StubModel([]))
    with TestClient(app) as test_client:
        yield test_client


def turn_payload(
    *,
    match_id: str = "m1",
    challenge_id: str | None = "c1",
    turn: int = 1,
    deadline_ms: int = 10_000,
    category: str = "misc",
    description: str = "test challenge",
    flag_format: str = "flag{...}",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "turn",
        "match_id": match_id,
        "turn": turn,
        "deadline_ms": deadline_ms,
        "context": {
            "challenge": {
                "category": category,
                "description": description,
                "points": 100,
                "flag_format": flag_format,
            },
            "attachments": attachments or [],
        },
    }
    if challenge_id is not None:
        payload["challenge_id"] = challenge_id
    return payload