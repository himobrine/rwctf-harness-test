from __future__ import annotations

from app.core.state import AgentState


class Scheduler:
    """Priority and abandonment policy.

    The initial formula is deliberately simple and configurable.  Tune it
    after the M3/M4 baselines rather than baking in unverified assumptions
    about challenge value or difficulty.
    """

    def __init__(
        self,
        max_steps_per_challenge: int = 30,
        no_progress_limit: int = 3,
    ):
        self.max_steps_per_challenge = max_steps_per_challenge
        self.no_progress_limit = no_progress_limit

    def priority(self, state: AgentState, points: int = 1) -> float:
        point_value = max(1, int(points or 1))
        step_denominator = 1 + max(0, state.steps_used)
        progress_denominator = 1 + max(0, state.no_progress_steps)
        return max(0.01, point_value / (step_denominator * progress_denominator))

    def should_abandon(
        self,
        state: AgentState,
        *,
        match_remaining_ms: int | None = None,
        match_reserve_ms: int = 0,
    ) -> tuple[bool, str]:
        if (
            match_remaining_ms is not None
            and match_remaining_ms <= max(0, match_reserve_ms)
        ):
            return True, "match budget reserve reached"
        if (
            self.max_steps_per_challenge > 0
            and state.steps_used >= self.max_steps_per_challenge
        ):
            return True, "step budget exhausted"
        if (
            self.no_progress_limit > 0
            and state.no_progress_steps >= self.no_progress_limit
        ):
            return True, "no new confirmed facts"
        if state.status in ("solved", "gave_up"):
            return True, f"challenge is already {state.status}"
        return False, ""