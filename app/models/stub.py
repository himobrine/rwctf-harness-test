from __future__ import annotations

from collections.abc import Iterable

from app.agent.autonomy import AutonomousController
from app.models.base import Decision, ModelRequest


class StubModel:
    """Deterministic scripted model for contract/orchestration tests."""

    def __init__(self, decisions: Iterable[Decision] | None = None):
        self.decisions = list(decisions or [])
        self.calls = 0

    def decide(self, request: ModelRequest) -> Decision:
        self.calls += 1
        if self.decisions:
            return self.decisions.pop(0)
        return Decision(action="give_up", reason="stub decisions exhausted")


class HeuristicModel:
    """Zero-cost autonomous planner used when no real model is configured.

    The planning, reflection and loop-detection logic lives in
    ``AutonomousController`` so a real LLM can reuse the same state machine.
    """

    def __init__(self, controller: AutonomousController | None = None):
        self.calls = 0
        self.controller = controller or AutonomousController()

    def decide(self, request: ModelRequest) -> Decision:
        self.calls += 1
        challenge = request.challenge if isinstance(request.challenge, dict) else {}
        target = challenge.get("target")
        category = str(challenge.get("category") or "")
        self.controller.ensure_plan(
            request.state,
            request.workspace_files,
            target,
            category,
        )
        return self.controller.next_decision(
            request.state,
            request.observations,
            target,
            category,
        )