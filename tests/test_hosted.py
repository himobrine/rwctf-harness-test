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

def test_settings_infer_model_from_benchmark(monkeypatch) -> None:
    for name in (
        "MODEL_BASE_URL",
        "MODEL_API_KEY",
        "MODEL_API_KEY_FILE",
        "MODEL_NAME",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "OPENAI_API_KEY",
        "OPENAI_MODEL",
        "BENCHMARK_BASE_URL",
        "BENCHMARK_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BENCHMARK_BASE_URL", "http://model-proxy.test:8090")
    monkeypatch.setenv("BENCHMARK_TOKEN", "bench-token")
    monkeypatch.setenv("MODEL_NAME", "arena-model")

    settings = Settings.from_env()

    assert settings.model_base_url == "http://model-proxy.test:8090/v1"
    assert settings.model_api_key == "bench-token"
    assert settings.model_benchmark_token == "bench-token"
    assert settings.model_name == "arena-model"
    assert settings.model_source == "benchmark-inferred"


def test_router_allows_model_without_api_key() -> None:
    from app.models.router import ModelRouter

    settings = Settings(
        model_base_url="http://127.0.0.1:9/v1",
        model_api_key="",
        model_name="local-model",
        model_source="benchmark-inferred",
    )

    info = ModelRouter(settings).describe()

    assert info["configured"] is True
    assert info["model"] == "local-model"
    assert info["key_set"] is False


def test_autonomy_replans_instead_of_giving_up() -> None:
    from app.agent.autonomy import AutonomousController, action_signature
    from app.core.state import AgentState

    controller = AutonomousController()
    state = AgentState(match_id="m1", challenge_id="c1")
    controller.ensure_plan(state, ["a.txt", "b.bin"], None, "misc")
    assert state.plan

    # Simulate the first wave being fully consumed.
    for step in list(state.plan):
        state.action_counts[
            action_signature(step.get("tool"), step.get("args"))
        ] = 1
        state.complete_plan_step(str(step["id"]), "done", "test")

    decision = controller.next_decision(state, [])

    # An exhausted recon wave must trigger the next wave, never give_up.
    assert decision.action != "give_up"
    assert decision.action == "tool_call"
    assert any(
        step["status"] in {"pending", "active"} for step in state.plan
    )
