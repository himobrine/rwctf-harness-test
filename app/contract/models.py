from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChallengeInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    category: str = "misc"
    description: str = ""
    points: int = 1
    flag_format: str | None = None


class Attachment(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    url: str | None = None
    sha256: str | None = None
    # Local workspace-relative path, used by tests and pre-mounted sandboxes.
    path: str | None = None


class Target(BaseModel):
    model_config = ConfigDict(extra="allow")

    host: str
    port: int | None = None


class TurnContext(BaseModel):
    model_config = ConfigDict(extra="allow")

    challenge: ChallengeInfo = Field(default_factory=ChallengeInfo)
    attachments: list[Attachment] = Field(default_factory=list)
    target: Target | None = None
    observation: Any | None = None


class ChallengeRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["challenge"] = "challenge"
    match_id: str
    challenge_id: str | None = None
    nonce: str
    deadline_ms: int = 5000


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["turn"] = "turn"
    match_id: str
    challenge_id: str | None = None
    turn: int
    deadline_ms: int = 60000
    # Hosted solver can ask the agent to drop a terminal (gave_up) state and
    # retry the challenge with a fresh plan.
    reset: bool = False
    context: TurnContext = Field(default_factory=TurnContext)


class FlagSubmission(BaseModel):
    model_config = ConfigDict(extra="allow")

    challenge_id: str
    value: str
    confidence: float = 0.0
    evidence_ref: str | None = None


class Usage(BaseModel):
    model_config = ConfigDict(extra="allow")

    steps: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0


class TurnResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["turn_result"] = "turn_result"
    status: Literal["in_progress", "solved", "gave_up", "error"]
    message: str
    flag: FlagSubmission | None = None
    usage: Usage = Field(default_factory=Usage)
    trace_id: str


class ChallengeAck(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["challenge_ack"] = "challenge_ack"
    nonce: str


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Literal["error"] = "error"
    code: str
    message: str
    retryable: bool = False
    trace_id: str