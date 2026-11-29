from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.arena.client import ArenaChallenge, ArenaError, _parse_challenge
from app.config import Settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import arena_solver  # noqa: E402


class FakeArena:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[str] = []

    def start(self, code: str):
        self.calls.append(code)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_settings_accept_openai_aliases(monkeypatch) -> None:
    for name in ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://model-proxy.local:8090/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OPENAI_MODEL", "arena-model")

    settings = Settings.from_env()

    assert settings.model_base_url == "http://model-proxy.local:8090/v1"
    assert settings.model_api_key == "sk-test"
    assert settings.model_name == "arena-model"


def test_settings_model_env_wins_over_alias(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://alias/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "alias-key")
    monkeypatch.setenv("OPENAI_MODEL", "alias-model")
    monkeypatch.setenv("MODEL_BASE_URL", "http://primary/v1")
    monkeypatch.setenv("MODEL_API_KEY", "primary-key")
    monkeypatch.setenv("MODEL_NAME", "primary-model")

    settings = Settings.from_env()

    assert settings.model_base_url == "http://primary/v1"
    assert settings.model_api_key == "primary-key"
    assert settings.model_name == "primary-model"


def test_challenge_tracks_multiple_flags() -> None:
    challenge = _parse_challenge(
        {
            "unique_code": "c1",
            "flag_count": 2,
            "correct_flag_count": 1,
            "is_completed": False,
            "status": "in_progress",
        }
    )

    assert challenge is not None
    assert challenge.flag_count == 2
    assert challenge.correct_flag_count == 1
    assert challenge.solved is False


def test_start_challenge_retries_pending(monkeypatch) -> None:
    monkeypatch.setattr(arena_solver.time, "sleep", lambda _delay: None)
    arena = FakeArena(
        [
            {"container_status": "pending"},
            {"container_status": "running", "target": "10.0.0.1:80"},
        ]
    )

    payload = arena_solver.start_challenge(arena, "c1", delay=0)

    assert payload["container_status"] == "running"
    assert arena.calls == ["c1", "c1"]


def test_start_challenge_retries_503(monkeypatch) -> None:
    monkeypatch.setattr(arena_solver.time, "sleep", lambda _delay: None)
    arena = FakeArena(
        [
            ArenaError("busy", status_code=503, code="resource_unavailable"),
            {"container_status": "running"},
        ]
    )

    payload = arena_solver.start_challenge(arena, "c1")

    assert payload["container_status"] == "running"
    assert len(arena.calls) == 2


def test_start_challenge_does_not_retry_real_errors() -> None:
    arena = FakeArena(
        [ArenaError("missing", status_code=404, code="challenge_not_found")]
    )

    with pytest.raises(ArenaError):
        arena_solver.start_challenge(arena, "c1")
    assert arena.calls == ["c1"]


def test_submit_flag_reports_duplicate_as_accepted() -> None:
    class DupArena:
        def submit(self, code: str, flag: str):
            raise ArenaError("duplicate", status_code=409, code="duplicate")

    result = arena_solver.submit_flag(DupArena(), "c1", "rwctf{x}")

    assert result is not None
    assert result["duplicate"] is True


def test_flag_completed_prefers_platform_fields() -> None:
    challenge = ArenaChallenge(unique_code="c1", flag_count=2)

    assert arena_solver.flag_completed({"correct": True}, challenge) is False
    assert (
        arena_solver.flag_completed(
            {"correct": True, "correct_flag_count": 2, "total_flag_count": 2},
            challenge,
        )
        is True
    )
    assert arena_solver.flag_completed({"is_completed": True}, challenge) is True


def test_time_budget() -> None:
    args = SimpleNamespace(max_seconds=10)
    assert arena_solver.time_budget_exhausted(args, arena_solver.time.monotonic()) is False
    assert (
        arena_solver.time_budget_exhausted(args, arena_solver.time.monotonic() - 11)
        is True
    )
    assert (
        arena_solver.time_budget_exhausted(
            SimpleNamespace(max_seconds=0),
            arena_solver.time.monotonic() - 10_000,
        )
        is False
    )