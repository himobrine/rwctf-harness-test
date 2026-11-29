from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.state import AgentState


@dataclass
class Decision:
    action: str
    reason: str = ""
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    flag: str | None = None
    confidence: float = 0.0
    evidence_ref: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Decision":
        action = str(data.get("action") or "continue").strip().lower()
        if action not in {"tool_call", "submit_flag", "give_up", "continue"}:
            action = "continue"
        args = data.get("args")
        return cls(
            action=action,
            reason=str(data.get("reason") or ""),
            tool=str(data["tool"]) if data.get("tool") else None,
            args=args if isinstance(args, dict) else {},
            flag=str(data["flag"]) if data.get("flag") else None,
            confidence=float(data.get("confidence") or 0.0),
            evidence_ref=str(data["evidence_ref"]) if data.get("evidence_ref") else None,
        )


@dataclass
class ModelRequest:
    challenge: dict[str, Any]
    state: AgentState
    observations: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    workspace_files: list[str]
    remaining_ms: int
    match_remaining_ms: int = 0
    timeout_seconds: float = 30.0


class ModelClient(Protocol):
    def decide(self, request: ModelRequest) -> Decision:
        ...