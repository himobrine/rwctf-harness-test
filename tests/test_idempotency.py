from __future__ import annotations

import threading
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.idempotency import IdempotencyStore
from app.main import create_app
from app.models.base import Decision
from app.models.stub import StubModel
from app.storage.db import Database
from tests.conftest import turn_payload


def test_sequential_duplicate_returns_cache(settings) -> None:
    model = StubModel([Decision(action="give_up", reason="once")])
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        headers = {"Idempotency-Key": "k1"}
        first = client.post("/v1/turn", json=turn_payload(), headers=headers)
        second = client.post("/v1/turn", json=turn_payload(), headers=headers)
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json() == second.json()
        assert second.headers.get("X-Idempotent-Replay") == "true"
        assert model.calls == 1


def test_same_key_different_body_conflicts(settings) -> None:
    app = create_app(settings, model=StubModel([Decision(action="give_up")]))
    with TestClient(app) as client:
        headers = {"Idempotency-Key": "same-key"}
        first = client.post("/v1/turn", json=turn_payload(turn=1), headers=headers)
        second = client.post("/v1/turn", json=turn_payload(turn=2), headers=headers)
        assert first.status_code == 200
        assert second.status_code == 409
        assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_completed_record_survives_new_store(tmp_path: Path) -> None:
    db_path = tmp_path / "idem.db"
    db = Database(db_path)
    db.init_schema()
    store = IdempotencyStore(db)
    assert store.begin("k", "hash").status == "new"
    store.complete("k", {"ok": True})
    db.close()

    db2 = Database(db_path)
    db2.init_schema()
    store2 = IdempotencyStore(db2)
    result = store2.begin("k", "hash")
    assert result.status == "cached"
    assert result.record is not None
    assert result.record.response == {"ok": True}
    db2.close()


def test_concurrent_duplicate_waits_for_completion(tmp_path: Path) -> None:
    db = Database(tmp_path / "concurrent.db")
    db.init_schema()
    store = IdempotencyStore(db)
    started = threading.Event()
    second_began = threading.Event()
    release = threading.Event()
    second_result: dict = {}

    def first() -> None:
        assert store.begin("k", "hash").status == "new"
        started.set()
        release.wait(2)
        store.complete("k", {"value": 1})

    def second() -> None:
        started.wait(2)
        begin = store.begin("k", "hash")
        second_result["begin"] = begin.status
        second_began.set()
        record = store.wait("k", 2)
        second_result["record"] = record

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    started.wait(2)
    second_began.wait(2)
    release.set()
    t1.join(2)
    t2.join(2)

    assert second_result["begin"] == "in_flight"
    record = second_result["record"]
    assert record is not None
    assert record.status == "completed"
    assert record.response == {"value": 1}
    db.close()


def test_stale_in_flight_with_side_effect_fails_closed(tmp_path: Path) -> None:
    db = Database(tmp_path / "side_effect.db")
    db.init_schema()
    store = IdempotencyStore(db, stale_after_seconds=-1)
    assert store.begin("k", "hash").status == "new"
    store.record_side_effect("k", "flag_submit", {"flag": "x"}, done=False)
    store.mark_stale_in_flight()

    result = store.begin("k", "hash")
    assert result.status == "terminal"
    assert result.record is not None
    assert result.record.error is not None
    assert result.record.error["code"] == "SIDE_EFFECT_UNKNOWN"
    db.close()


def test_stale_in_flight_with_done_side_effect_also_fails_closed(tmp_path: Path) -> None:
    db = Database(tmp_path / "side_effect_done.db")
    db.init_schema()
    store = IdempotencyStore(db, stale_after_seconds=-1)
    assert store.begin("k", "hash").status == "new"
    store.record_side_effect("k", "flag_submit", {"flag": "x"}, done=False)
    store.record_side_effect("k", "flag_submit", {"flag": "x"}, done=True)
    store.mark_stale_in_flight()

    result = store.begin("k", "hash")
    assert result.status == "terminal"
    assert result.record is not None
    assert result.record.error is not None
    assert result.record.error["code"] == "SIDE_EFFECT_UNKNOWN"
    db.close()


def test_stale_in_flight_without_side_effect_is_retryable(tmp_path: Path) -> None:
    db = Database(tmp_path / "stale.db")
    db.init_schema()
    store = IdempotencyStore(db, stale_after_seconds=-1)
    assert store.begin("k", "hash").status == "new"
    store.mark_stale_in_flight()

    result = store.begin("k", "hash")
    assert result.status == "new"
    db.close()


def test_retryable_failure_can_retry(tmp_path: Path) -> None:
    db = Database(tmp_path / "retry.db")
    db.init_schema()
    store = IdempotencyStore(db)
    assert store.begin("k", "hash").status == "new"
    store.fail("k", {"code": "TIMEOUT", "retryable": True}, retryable=True)
    assert store.begin("k", "hash").status == "new"
    db.close()