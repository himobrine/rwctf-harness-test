from __future__ import annotations

from app.core.compression import compress_state, maybe_compress
from app.core.state import AgentState


def test_compress_state_bounds_and_preserves_evidence() -> None:
    state = AgentState(match_id="m1", challenge_id="c1")
    state.current_goal = "find the flag"
    state.plan = [
        {
            "id": f"p{i}",
            "goal": "step",
            "tool": "file",
            "args": {},
            "status": "done",
        }
        for i in range(60)
    ]
    for i in range(30):
        state.record_fact(f"fact {i}", f"evidence/m1/c1/{i}.txt")
        state.record_reflection(f"reflection {i}")
        state.record_observation({"tool": "file", "summary": f"obs {i}"})

    summary = compress_state(state, max_chars=1200)
    assert len(summary) <= 1200
    assert len(state.confirmed_facts) <= 20
    assert len(state.reflections) <= 10
    assert len(state.observations) <= 10
    assert "evidence_refs" in summary
    assert state.summary == summary


def test_maybe_compress_threshold() -> None:
    state = AgentState(match_id="m1", challenge_id="c1")
    assert maybe_compress(state, 1_000_000) is False
    state.record_reflection("x" * 5000)
    assert maybe_compress(state, 1000) is True
    assert len(state.summary) <= 1000