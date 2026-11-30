from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentState:
    match_id: str
    challenge_id: str
    status: str = "active"
    confirmed_facts: list[dict[str, Any]] = field(default_factory=list)
    failed_directions: list[dict[str, Any]] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    summary: str = ""
    steps_used: int = 0
    tool_calls: int = 0
    no_progress_steps: int = 0
    observations: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None
    solved_flag: str | None = None
    solved_evidence_ref: str | None = None
    solved_confidence: float = 0.0

    # Autonomous loop state.
    plan: list[dict[str, Any]] = field(default_factory=list)
    current_goal: str = ""
    strategy: str = "recon"
    reflections: list[str] = field(default_factory=list)
    action_counts: dict[str, int] = field(default_factory=dict)
    discovered_files: list[str] = field(default_factory=list)
    analyzed_files: list[str] = field(default_factory=list)
    # File-type facts learned from the `file` tool, keyed by workspace path.
    file_types: dict[str, str] = field(default_factory=dict)
    pending_flag: str | None = None
    pending_flag_evidence_ref: str | None = None
    pending_flag_confidence: float = 0.0
    rejected_flags: list[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.updated_at = time.time()

    def record_fact(
        self,
        fact: str,
        evidence_ref: str | None = None,
        confidence: float = 0.8,
    ) -> None:
        fact = fact.strip()
        if not fact:
            return
        # Avoid unbounded duplicates in the prompt.
        if any(item.get("fact") == fact for item in self.confirmed_facts):
            return
        self.confirmed_facts.append(
            {
                "id": f"f{len(self.confirmed_facts) + 1}",
                "fact": fact[:2000],
                "evidence_ref": evidence_ref,
                "confidence": max(0.0, min(1.0, confidence)),
            }
        )
        self.confirmed_facts = self.confirmed_facts[-50:]
        self.no_progress_steps = 0
        self.touch()

    def record_failure(self, direction: str, reason: str, steps: int = 1) -> None:
        self.failed_directions.append(
            {
                "direction": direction[:500],
                "reason": reason[:1000],
                "steps": steps,
                "at": time.time(),
            }
        )
        self.failed_directions = self.failed_directions[-50:]
        self.touch()

    def record_observation(self, observation: dict[str, Any], max_items: int = 10) -> None:
        self.observations.append(observation)
        self.observations = self.observations[-max_items:]
        self.touch()

    def add_question(self, question: str) -> None:
        question = question.strip()
        if question and question not in self.open_questions:
            self.open_questions.append(question[:500])
            self.open_questions = self.open_questions[-20:]
            self.touch()

    def set_plan(self, steps: list[dict[str, Any]]) -> None:
        normalized: list[dict[str, Any]] = []
        for index, step in enumerate(steps[:50]):
            normalized.append(
                {
                    "id": str(step.get("id") or f"p{index + 1}"),
                    "goal": str(step.get("goal") or ""),
                    "tool": step.get("tool"),
                    "args": step.get("args") or {},
                    "status": str(step.get("status") or "pending"),
                    "note": str(step.get("note") or ""),
                }
            )
        self.plan = normalized
        self.touch()

    def next_plan_step(self) -> dict[str, Any] | None:
        # An active step from a previous turn is resumed first.  This makes
        # a deadline-truncated turn continue exactly where it stopped.
        for step in self.plan:
            if step.get("status") == "active":
                return step
        for step in self.plan:
            if step.get("status") == "pending":
                step["status"] = "active"
                self.touch()
                return step
        return None

    def complete_plan_step(self, step_id: str, status: str = "done", note: str = "") -> None:
        for step in self.plan:
            if step.get("id") == step_id:
                step["status"] = status
                if note:
                    step["note"] = note[:500]
                self.touch()
                return

    def finish_plan(self, note: str) -> None:
        for step in self.plan:
            if step.get("status") in {"pending", "active"}:
                step["status"] = "skipped"
                step["note"] = note[:500]
        self.touch()

    def compact_plan(self, keep_completed: int = 12) -> None:
        """Keep open work and a short history so new waves can be appended."""
        open_steps = [
            step
            for step in self.plan
            if step.get("status") in {"pending", "active"}
        ]
        completed = [
            step
            for step in self.plan
            if step.get("status") not in {"pending", "active"}
        ]
        self.plan = completed[-max(0, keep_completed):] + open_steps
        self.touch()

    def record_action(self, signature: str) -> int:
        signature = signature[:500]
        count = self.action_counts.get(signature, 0) + 1
        self.action_counts[signature] = count
        if len(self.action_counts) > 500:
            # Keep the most recent signatures to bound memory.
            self.action_counts = dict(list(self.action_counts.items())[-250:])
        self.touch()
        return count

    def record_reflection(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self.reflections.append(text[:1000])
        self.reflections = self.reflections[-20:]
        self.touch()

    def mark_discovered(self, paths: list[str]) -> None:
        for path in paths:
            if path and path not in self.discovered_files:
                self.discovered_files.append(path[:500])
        self.discovered_files = self.discovered_files[-100:]
        self.touch()

    def mark_analyzed(self, path: str) -> None:
        if path and path not in self.analyzed_files:
            self.analyzed_files.append(path[:500])
        self.analyzed_files = self.analyzed_files[-100:]
        self.touch()

    def set_pending_flag(
        self,
        flag: str,
        evidence_ref: str | None,
        confidence: float = 0.8,
    ) -> None:
        self.pending_flag = flag.strip()
        self.pending_flag_evidence_ref = evidence_ref
        self.pending_flag_confidence = max(0.0, min(1.0, confidence))
        self.touch()

    def clear_pending_flag(self) -> None:
        self.pending_flag = None
        self.pending_flag_evidence_ref = None
        self.pending_flag_confidence = 0.0
        self.touch()

    def mark_flag_rejected(self, flag: str) -> None:
        flag = flag.strip()
        if flag and flag not in self.rejected_flags:
            self.rejected_flags.append(flag[:256])
            self.rejected_flags = self.rejected_flags[-20:]
        if self.pending_flag == flag:
            self.pending_flag = None
            self.pending_flag_evidence_ref = None
            self.pending_flag_confidence = 0.0
        self.touch()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "match_id": self.match_id,
            "challenge_id": self.challenge_id,
            "status": self.status,
            "confirmed_facts": self.confirmed_facts,
            "failed_directions": self.failed_directions,
            "open_questions": self.open_questions,
            "summary": self.summary,
            "steps_used": self.steps_used,
            "tool_calls": self.tool_calls,
            "no_progress_steps": self.no_progress_steps,
            "observations": self.observations,
            "last_error": self.last_error,
            "solved_flag": self.solved_flag,
            "solved_evidence_ref": self.solved_evidence_ref,
            "solved_confidence": self.solved_confidence,
            "plan": self.plan,
            "current_goal": self.current_goal,
            "strategy": self.strategy,
            "reflections": self.reflections,
            "action_counts": self.action_counts,
            "discovered_files": self.discovered_files,
            "analyzed_files": self.analyzed_files,
            "file_types": self.file_types,
            "pending_flag": self.pending_flag,
            "pending_flag_evidence_ref": self.pending_flag_evidence_ref,
            "pending_flag_confidence": self.pending_flag_confidence,
            "rejected_flags": self.rejected_flags,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentState":
        return cls(
            match_id=str(data.get("match_id", "")),
            challenge_id=str(data.get("challenge_id", "")),
            status=str(data.get("status", "active")),
            confirmed_facts=list(data.get("confirmed_facts") or []),
            failed_directions=list(data.get("failed_directions") or []),
            open_questions=list(data.get("open_questions") or []),
            summary=str(data.get("summary") or ""),
            steps_used=int(data.get("steps_used") or 0),
            tool_calls=int(data.get("tool_calls") or 0),
            no_progress_steps=int(data.get("no_progress_steps") or 0),
            observations=list(data.get("observations") or []),
            last_error=data.get("last_error"),
            solved_flag=data.get("solved_flag"),
            solved_evidence_ref=data.get("solved_evidence_ref"),
            solved_confidence=float(data.get("solved_confidence") or 0.0),
            plan=list(data.get("plan") or []),
            current_goal=str(data.get("current_goal") or ""),
            strategy=str(data.get("strategy") or "recon"),
            reflections=list(data.get("reflections") or []),
            action_counts=dict(data.get("action_counts") or {}),
            discovered_files=list(data.get("discovered_files") or []),
            analyzed_files=list(data.get("analyzed_files") or []),
            file_types=dict(data.get("file_types") or {}),
            pending_flag=data.get("pending_flag"),
            pending_flag_evidence_ref=data.get("pending_flag_evidence_ref"),
            pending_flag_confidence=float(data.get("pending_flag_confidence") or 0.0),
            rejected_flags=list(data.get("rejected_flags") or []),
            updated_at=float(data.get("updated_at") or time.time()),
        )