from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.contract.models import ChallengeRequest, TurnRequest, TurnResponse, Usage
from app.core.state import AgentState


@dataclass
class TurnInput:
    match_id: str
    challenge_id: str
    turn: int
    deadline_ms: int
    category: str
    description: str
    points: int
    flag_format: str | None
    attachments: list[dict[str, Any]]
    target: dict[str, Any] | None
    observation: Any | None
    trace_id: str
    reset: bool = False


def to_turn_input(
    request: TurnRequest,
    trace_id: str,
    *,
    fallback_challenge_id: str | None = None,
) -> TurnInput:
    challenge_id = (
        request.challenge_id
        or fallback_challenge_id
        or f"turn-{request.turn}"
    )
    context = request.context
    return TurnInput(
        match_id=request.match_id,
        challenge_id=challenge_id,
        turn=request.turn,
        deadline_ms=request.deadline_ms,
        category=context.challenge.category,
        description=context.challenge.description,
        points=context.challenge.points,
        flag_format=context.challenge.flag_format,
        attachments=[attachment.model_dump() for attachment in context.attachments],
        target=context.target.model_dump() if context.target else None,
        observation=context.observation,
        trace_id=trace_id,
        reset=bool(request.reset),
    )


def to_turn_response(
    *,
    status: str,
    message: str,
    flag: dict[str, Any] | None,
    usage: Usage,
    trace_id: str,
) -> dict[str, Any]:
    response = TurnResponse(
        status=status,  # type: ignore[arg-type]
        message=message,
        flag=flag,  # type: ignore[arg-type]
        usage=usage,
        trace_id=trace_id,
    )
    return response.model_dump(mode="json")


def challenge_ack(request: ChallengeRequest) -> dict[str, Any]:
    return {"type": "challenge_ack", "nonce": request.nonce}


def state_flag_payload(
    state: AgentState,
    flag: str,
    confidence: float,
    evidence_ref: str | None,
) -> dict[str, Any]:
    return {
        "challenge_id": state.challenge_id,
        "value": flag,
        "confidence": confidence,
        "evidence_ref": evidence_ref,
    }