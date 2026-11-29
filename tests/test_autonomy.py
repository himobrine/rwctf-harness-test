from __future__ import annotations

from pathlib import Path

from app.agent.autonomy import AutonomousController
from app.core.evidence import EvidenceStore
from app.core.state import AgentState
from app.tools.registry import ToolContext, ToolRegistry
from tests.conftest import ROOT


def test_target_builds_web_plan() -> None:
    controller = AutonomousController()
    state = AgentState(match_id="m1", challenge_id="c1")
    controller.ensure_plan(
        state,
        [],
        {"host": "10.1.2.3", "port": 8080},
    )
    assert state.plan
    assert state.strategy == "web"
    assert any(step["tool"] == "curl" for step in state.plan)
    assert any("10.1.2.3:8080" in step["args"]["url"] for step in state.plan)

    decision = controller.next_decision(state, [])
    assert decision.action == "tool_call"
    assert decision.tool == "curl"


def test_curl_rejects_non_target_host(tmp_path: Path) -> None:
    workspace = tmp_path / "workspaces" / "m1" / "c1"
    workspace.mkdir(parents=True)
    registry = ToolRegistry(
        ROOT / "tools.yaml",
        EvidenceStore(tmp_path / "data"),
        tmp_path / "workspaces",
    )
    result = registry.execute(
        "curl",
        {"url": "http://evil.example/"},
        ToolContext(
            match_id="m1",
            challenge_id="c1",
            workspace=workspace,
            target={"host": "10.1.2.3", "port": 8080},
        ),
    )
    assert result.status == "error"
    assert "does not match" in result.summary

def test_flag_format_placeholder_is_ignored() -> None:
    controller = AutonomousController()
    state = AgentState(match_id="m1", challenge_id="c1")

    placeholder = {
        "summary": "Flag format: rwctf{...}",
        "key_findings": ["rwctf{...}"],
    }
    assert controller._flag_from_observation(placeholder, state) is None

    real = {
        "summary": "found rwctf{corrupted_gi_works}",
        "key_findings": ["rwctf{corrupted_gi_works}"],
    }
    assert (
        controller._flag_from_observation(real, state)
        == "rwctf{corrupted_gi_works}"
    )


def test_handout_placeholder_flags_are_ignored() -> None:
    controller = AutonomousController()
    state = AgentState(match_id="m1", challenge_id="c1")
    for value in ("rwctf{test}", "rwctf{demo}", "flag{sample}"):
        observation = {"summary": f"handout flag.txt: {value}", "key_findings": [value]}
        assert controller._flag_from_observation(observation, state) is None
