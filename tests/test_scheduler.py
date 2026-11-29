from __future__ import annotations

from app.core.scheduler import Scheduler
from app.core.state import AgentState


def test_step_budget_triggers_abandon() -> None:
    scheduler = Scheduler(max_steps_per_challenge=2, no_progress_limit=3)
    state = AgentState(match_id="m1", challenge_id="c1", steps_used=2)
    abandon, reason = scheduler.should_abandon(state)
    assert abandon is True
    assert "step budget" in reason


def test_no_progress_triggers_abandon() -> None:
    scheduler = Scheduler(max_steps_per_challenge=30, no_progress_limit=2)
    state = AgentState(match_id="m1", challenge_id="c1", no_progress_steps=2)
    abandon, reason = scheduler.should_abandon(state)
    assert abandon is True
    assert "no new confirmed facts" in reason


def test_priority_decreases_with_usage() -> None:
    scheduler = Scheduler()
    fresh = AgentState(match_id="m1", challenge_id="c1")
    used = AgentState(match_id="m1", challenge_id="c1", steps_used=5, no_progress_steps=2)
    assert scheduler.priority(fresh, 100) > scheduler.priority(used, 100)