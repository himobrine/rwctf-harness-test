from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.match import MatchStore
from app.main import create_app
from app.models.stub import StubModel
from app.storage.db import Database
from tests.conftest import turn_payload


def test_match_clock_persists_and_expires(tmp_path: Path) -> None:
    db = Database(tmp_path / "match.db")
    db.init_schema()
    store = MatchStore(db)
    clock = store.get_or_create("m1", 10_000)
    assert clock.budget_ms == 10_000
    assert clock.remaining_ms() > 0

    db.execute(
        "UPDATE matches SET started_at = ? WHERE match_id = ?",
        (time.time() - 20, "m1"),
    )
    clock2 = store.get("m1")
    assert clock2 is not None
    assert clock2.remaining_ms() == 0
    assert clock2.reserve_reached(1000)
    db.close()


def test_match_budget_reserve_abandons_turn(settings) -> None:
    limited = dataclasses.replace(
        settings,
        match_budget_ms=10_000,
        match_reserve_ms=9_000,
    )
    app = create_app(limited, model=StubModel([]))
    app.state.match_store.get_or_create("m1", limited.match_budget_ms)
    app.state.match_store.db.execute(
        "UPDATE matches SET started_at = ? WHERE match_id = ?",
        (time.time() - 20, "m1"),
    )
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "gave_up"
        assert "match budget" in body["message"]
        assert body["usage"]["steps"] == 0