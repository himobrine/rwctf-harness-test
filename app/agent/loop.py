from __future__ import annotations

import hashlib
import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.agent.autonomy import AutonomousController, action_signature
from app.agent.flags import is_placeholder_flag
from app.config import Settings
from app.contract.adapter import TurnInput, state_flag_payload
from app.core.compression import maybe_compress
from app.contract.models import Usage
from app.core.deadline import DeadlineBudget
from app.core.errors import ModelError
from app.core.logging import log_event
from app.core.match import MatchStore
from app.core.memory import MemoryStore
from app.core.metrics import Metrics
from app.core.processes import CleanupService
from app.core.queue import QueueStore
from app.core.scheduler import Scheduler
from app.core.state import AgentState
from app.models.base import Decision, ModelRequest
from app.models.router import ModelRouter
from app.models.stub import HeuristicModel
from app.tools.registry import ToolContext, ToolRegistry

_SAFE_PATH = re.compile(r"[^A-Za-z0-9_.-]")
_FLAG_DEFAULT = re.compile(r"\S{3,256}")
_MAX_ATTACHMENT_BYTES = 67_108_864


@dataclass
class TurnOutcome:
    status: str
    message: str
    flag: dict[str, Any] | None
    usage: Usage
    state: AgentState


class AgentLoop:
    """Single-turn ReAct loop with durable memory and tool policy."""

    def __init__(
        self,
        settings: Settings,
        memory: MemoryStore,
        tools: ToolRegistry,
        model: ModelRouter,
        scheduler: Scheduler,
        queue: QueueStore,
        match_store: MatchStore,
        *,
        autonomy: AutonomousController | None = None,
        cleanup: CleanupService | None = None,
        metrics: Metrics | None = None,
        logger: logging.Logger | None = None,
    ):
        self.settings = settings
        self.memory = memory
        self.tools = tools
        self.model = model
        self.scheduler = scheduler
        self.queue = queue
        self.match_store = match_store
        self.metrics = metrics
        self.autonomy = autonomy or AutonomousController()
        self.fallback_model = HeuristicModel(self.autonomy)
        self.cleanup = cleanup or CleanupService(
            tools.process_tracker,
            settings.workspace_dir,
            logger=logger,
        )
        self.logger = logger or logging.getLogger("agent")

    def run(self, turn: TurnInput, deadline: DeadlineBudget) -> TurnOutcome:
        with self.memory.lock(turn.match_id, turn.challenge_id):
            return self._run_locked(turn, deadline)

    def _run_locked(self, turn: TurnInput, deadline: DeadlineBudget) -> TurnOutcome:
        if turn.reset:
            # Hosted solver asks for a clean retry after a terminal state.
            # The environment may still be open, so drop only agent memory.
            self.memory.delete(turn.match_id, turn.challenge_id)
            log_event(
                self.logger,
                "memory_reset",
                match_id=turn.match_id,
                challenge_id=turn.challenge_id,
                turn=turn.turn,
            )
        state = self.memory.get_or_create(turn.match_id, turn.challenge_id)
        if state.status == "solved":
            self.queue.upsert(
                turn.match_id,
                turn.challenge_id,
                priority=self.scheduler.priority(state, turn.points),
                status="solved",
            )
            # Do not resend the flag on a later turn: the same flag may only
            # be submitted once.  A retry of the original turn is served by
            # the idempotency cache above this layer.
            return TurnOutcome(
                status="solved",
                message="challenge already solved; flag was submitted earlier",
                flag=None,
                usage=Usage(),
                state=state,
            )
        if state.status == "gave_up":
            self.queue.upsert(
                turn.match_id,
                turn.challenge_id,
                priority=self.scheduler.priority(state, turn.points),
                status="gave_up",
            )
            return TurnOutcome(
                status="gave_up",
                message="challenge was previously given up",
                flag=None,
                usage=Usage(),
                state=state,
            )

        if maybe_compress(state, self.settings.state_compress_bytes):
            self.memory.save(state)

        clock = self.match_store.get_or_create(
            turn.match_id,
            self.settings.match_budget_ms,
        )
        match_remaining_ms = clock.remaining_ms()
        if (
            match_remaining_ms <= self.settings.match_reserve_ms * 2
            and state.strategy != "degraded"
        ):
            state.strategy = "degraded"
            state.current_goal = "prioritize high-confidence evidence and final submission"
            state.record_reflection(
                "degraded mode: match budget is close to the reserve"
            )
        if (
            match_remaining_ms <= self.settings.match_reserve_ms
            and not state.pending_flag
        ):
            state.status = "gave_up"
            state.record_failure("scheduler", "match budget reserve reached")
            state.finish_plan("match budget reserve reached")
            state.summary = self._summarize(state, list(state.observations[-5:]))
            self.memory.save(state)
            self.queue.upsert(
                turn.match_id,
                turn.challenge_id,
                priority=self.scheduler.priority(state, turn.points),
                status="gave_up",
            )
            self.cleanup.cleanup_challenge(turn.match_id, turn.challenge_id)
            return TurnOutcome(
                status="gave_up",
                message="gave_up: match budget reserve reached",
                flag=None,
                usage=Usage(),
                state=state,
            )

        priority = self.scheduler.priority(state, turn.points)
        self.queue.upsert(
            turn.match_id,
            turn.challenge_id,
            priority=priority,
            status="active",
        )

        workspace = self._workspace(turn.match_id, turn.challenge_id)
        self._prepare_attachments(turn, workspace)
        workspace_files = self._list_workspace_files(workspace)
        self.autonomy.ensure_plan(
            state,
            workspace_files,
            turn.target,
            turn.category,
        )
        maybe_compress(state, self.settings.state_compress_bytes)
        self.memory.save(state)
        observations = list(state.observations[-5:])
        usage = Usage()

        while (
            deadline.can_start_step(self.settings.min_step_ms)
            and (
                usage.steps < self.settings.max_steps_per_turn
                or bool(state.pending_flag)
            )
        ):
            match_remaining_ms = clock.remaining_ms()
            abandon, reason = self.scheduler.should_abandon(
                state,
                match_remaining_ms=match_remaining_ms,
                match_reserve_ms=self.settings.match_reserve_ms,
            )
            if abandon and not state.pending_flag:
                state.status = "gave_up"
                state.record_failure("scheduler", reason or "abandon policy triggered")
                break

            request = ModelRequest(
                challenge={
                    "match_id": turn.match_id,
                    "challenge_id": turn.challenge_id,
                    "turn": turn.turn,
                    "category": turn.category,
                    "description": turn.description,
                    "points": turn.points,
                    "flag_format": turn.flag_format,
                    "target": turn.target,
                },
                state=state,
                observations=observations,
                tools=self.tools.available(),
                workspace_files=workspace_files,
                remaining_ms=deadline.remaining_work_ms,
                match_remaining_ms=match_remaining_ms,
                timeout_seconds=max(0.2, deadline.remaining_work_ms / 1000.0 - 0.2),
            )

            auto_submit = bool(state.pending_flag)
            if auto_submit:
                decision = Decision(
                    action="submit_flag",
                    flag=state.pending_flag,
                    confidence=state.pending_flag_confidence or 0.8,
                    evidence_ref=state.pending_flag_evidence_ref,
                    reason="auto-submit evidence-backed flag",
                )
                if self.metrics is not None:
                    self.metrics.inc("auto_submit_total")
            else:
                try:
                    decision = self.model.decide(request)
                except ModelError as exc:
                    # A model outage must not end the challenge.  Fall back to
                    # the deterministic planner for this step and keep the
                    # wall-clock budget in control.
                    state.last_error = str(exc)
                    state.record_failure("model", str(exc))
                    log_event(
                        self.logger,
                        "model_fallback",
                        level="warning",
                        match_id=turn.match_id,
                        challenge_id=turn.challenge_id,
                        turn=turn.turn,
                        error=str(exc),
                    )
                    try:
                        decision = self.fallback_model.decide(request)
                    except Exception as fallback_exc:  # noqa: BLE001
                        state.record_failure("model_fallback", str(fallback_exc))
                        decision = Decision(
                            action="continue",
                            reason="model and fallback both failed",
                        )

            if not auto_submit:
                usage.steps += 1
                usage.tokens_in += decision.tokens_in
                usage.tokens_out += decision.tokens_out
                state.steps_used += 1
                state.no_progress_steps += 1
                if decision.reason:
                    state.record_reflection(
                        f"{decision.action}: {decision.reason}"
                    )

            if decision.action == "tool_call":
                signature = action_signature(decision.tool, decision.args)
                repeat_count = state.record_action(signature)
                if repeat_count >= 3:
                    self.autonomy.skip_matching_step(
                        state,
                        decision.tool,
                        decision.args,
                        "repeated action without progress",
                    )
                    state.no_progress_steps += 1
                    state.record_failure(
                        "loop",
                        f"repeated action skipped: {signature[:200]}",
                    )
                    state.record_reflection(
                        f"loop detected; skipped repeated action {decision.tool} {decision.args}"
                    )
                    self.memory.save(state)
                    if self.metrics is not None:
                        self.metrics.inc("loop_detected_total", tool=decision.tool or "unknown")
                    log_event(
                        self.logger,
                        "loop_detected",
                        level="warning",
                        match_id=turn.match_id,
                        challenge_id=turn.challenge_id,
                        turn=turn.turn,
                        tool=decision.tool,
                    )
                    time.sleep(
                        min(0.5, max(0.0, deadline.remaining_work_ms / 1000.0))
                    )
                    continue

                result = self.tools.execute(
                    decision.tool,
                    decision.args,
                    ToolContext(
                        match_id=turn.match_id,
                        challenge_id=turn.challenge_id,
                        workspace=workspace,
                        target=turn.target,
                        deadline=deadline,
                    ),
                )
                usage.tool_calls += 1
                state.tool_calls += 1
                observation = {
                    "tool": decision.tool,
                    "args": decision.args,
                    "status": result.status,
                    "summary": result.summary,
                    "key_findings": result.key_findings,
                    "raw_ref": result.raw_ref,
                    "raw_bytes": result.raw_bytes,
                    "truncated": result.truncated,
                    "cached": result.cached,
                }
                observations.append(observation)
                observations = observations[-5:]
                state.record_observation(observation)
                self.autonomy.reflect(state, decision, observation)
                if result.status == "ok":
                    for finding in result.key_findings[:3]:
                        state.record_fact(finding, result.raw_ref)
                else:
                    state.last_error = result.summary
                self.memory.save(state)
                log_event(
                    self.logger,
                    "agent_step",
                    match_id=turn.match_id,
                    challenge_id=turn.challenge_id,
                    turn=turn.turn,
                    action="tool_call",
                    tool=decision.tool,
                    status=result.status,
                    steps=usage.steps,
                )
                continue

            if decision.action == "submit_flag":
                flag = (decision.flag or "").strip()
                valid, reason = self._valid_flag(flag, turn.flag_format)
                if not valid:
                    state.clear_pending_flag()
                    state.mark_flag_rejected(flag)
                    state.no_progress_steps += 1
                    state.record_failure("submit_flag", reason)
                    self.memory.save(state)
                    continue
                if decision.evidence_ref:
                    evidence_ref = decision.evidence_ref
                    try:
                        self.tools.evidence.metadata(evidence_ref)
                    except Exception:
                        state.clear_pending_flag()
                        state.mark_flag_rejected(flag)
                        state.no_progress_steps += 1
                        state.record_failure(
                            "submit_flag",
                            "evidence reference does not exist",
                        )
                        self.memory.save(state)
                        continue
                else:
                    evidence_ref = self._last_raw_ref(observations)
                if not evidence_ref and not self._fact_contains(state, flag):
                    state.clear_pending_flag()
                    state.mark_flag_rejected(flag)
                    state.no_progress_steps += 1
                    state.record_failure(
                        "submit_flag",
                        "no evidence reference for the submitted flag",
                    )
                    self.memory.save(state)
                    continue
                state.record_fact(
                    f"flag candidate: {flag}",
                    evidence_ref,
                    confidence=decision.confidence or 0.8,
                )
                state.solved_flag = flag
                state.solved_evidence_ref = evidence_ref
                state.solved_confidence = decision.confidence or 0.8
                state.status = "solved"
                state.clear_pending_flag()
                state.finish_plan("challenge solved")
                state.summary = self._summarize(state, observations)
                maybe_compress(state, self.settings.state_compress_bytes)
                self.memory.save(state)
                self.queue.set_status(turn.match_id, turn.challenge_id, "solved")
                log_event(
                    self.logger,
                    "flag_submit",
                    match_id=turn.match_id,
                    challenge_id=turn.challenge_id,
                    turn=turn.turn,
                    confidence=decision.confidence,
                    evidence_ref=evidence_ref,
                )
                self.cleanup.cleanup_challenge(
                    turn.match_id,
                    turn.challenge_id,
                    workspace,
                )
                return TurnOutcome(
                    status="solved",
                    message="flag submitted with evidence",
                    flag=state_flag_payload(
                        state,
                        flag,
                        decision.confidence or 0.8,
                        evidence_ref,
                    ),
                    usage=usage,
                    state=state,
                )

            if decision.action == "give_up":
                # A planner "plan exhausted" self-stop is advisory only.  The
                # wall-clock budget decides when the challenge ends; the
                # planner is asked for another wave instead of closing the
                # environment after a few steps.  Explicit model give_up for
                # other reasons is still honoured.
                reason_text = (decision.reason or "").lower()
                plan_exhausted = any(
                    marker in reason_text
                    for marker in (
                        "plan exhausted",
                        "autonomous plan",
                        "no new autonomous",
                        "waiting for wall clock",
                        "waiting for deadline",
                    )
                )
                if (
                    plan_exhausted
                    and deadline.can_start_step(self.settings.min_step_ms)
                    and clock.remaining_ms() > self.settings.match_reserve_ms
                ):
                    state.record_failure(
                        "give_up_ignored",
                        decision.reason or "model gave up",
                    )
                    state.record_reflection(
                        "ignored give_up while wall-clock budget remains; replanning"
                    )
                    self.autonomy.ensure_plan(
                        state,
                        workspace_files,
                        turn.target,
                        turn.category,
                        force=True,
                    )
                    log_event(
                        self.logger,
                        "give_up_ignored",
                        level="warning",
                        match_id=turn.match_id,
                        challenge_id=turn.challenge_id,
                        turn=turn.turn,
                        reason=decision.reason,
                        steps=usage.steps,
                    )
                    self.memory.save(state)
                    continue
                state.status = "gave_up"
                state.record_failure("give_up", decision.reason or "model gave up")
                state.finish_plan("challenge gave up")
                state.summary = self._summarize(state, observations)
                maybe_compress(state, self.settings.state_compress_bytes)
                self.memory.save(state)
                self.queue.set_status(turn.match_id, turn.challenge_id, "gave_up")
                log_event(
                    self.logger,
                    "give_up",
                    match_id=turn.match_id,
                    challenge_id=turn.challenge_id,
                    turn=turn.turn,
                    reason=decision.reason,
                    steps=usage.steps,
                )
                self.cleanup.cleanup_challenge(
                    turn.match_id,
                    turn.challenge_id,
                    workspace,
                )
                return TurnOutcome(
                    status="gave_up",
                    message=decision.reason or "gave up",
                    flag=None,
                    usage=usage,
                    state=state,
                )

            # action == "continue": record it so repeated no-op decisions
            # eventually hit the no-progress abandon policy.  A short sleep
            # keeps an exhausted rule-based planner from busy-spinning while
            # the real budget is still open.
            state.record_failure("continue", decision.reason or "model returned no action")
            self.memory.save(state)
            time.sleep(min(0.5, max(0.0, deadline.remaining_work_ms / 1000.0)))

        if state.status not in {"solved", "gave_up"}:
            abandon, reason = self.scheduler.should_abandon(
                state,
                match_remaining_ms=clock.remaining_ms(),
                match_reserve_ms=self.settings.match_reserve_ms,
            )
            if abandon:
                state.status = "gave_up"
                state.record_failure("scheduler", reason or "abandon policy triggered")
                state.finish_plan("challenge gave up")
            else:
                state.status = "in_progress"
        state.summary = self._summarize(state, observations)
        maybe_compress(state, self.settings.state_compress_bytes)
        self.memory.save(state)
        self.queue.set_status(turn.match_id, turn.challenge_id, state.status)
        if state.status in {"solved", "gave_up"}:
            self.cleanup.cleanup_challenge(
                turn.match_id,
                turn.challenge_id,
                workspace,
            )
        return TurnOutcome(
            status=state.status,
            message=self._message(state, usage),
            flag=None,
            usage=usage,
            state=state,
        )

    def _workspace(self, match_id: str, challenge_id: str) -> Path:
        safe_match = _SAFE_PATH.sub("_", match_id)[:80] or "match"
        safe_challenge = _SAFE_PATH.sub("_", challenge_id)[:80] or "challenge"
        workspace = self.settings.workspace_dir / safe_match / safe_challenge
        workspace.mkdir(parents=True, exist_ok=True)
        return workspace

    def _prepare_attachments(self, turn: TurnInput, workspace: Path) -> None:
        for attachment in turn.attachments:
            name = _SAFE_PATH.sub("_", str(attachment.get("name") or "attachment"))[:120]
            if not name:
                continue
            expected_sha = str(attachment.get("sha256") or "").strip().lower()
            local_path = attachment.get("path")
            if local_path:
                relative = Path(str(local_path))
                candidate = workspace / relative
                if not relative.is_absolute() and candidate.exists():
                    try:
                        size = candidate.stat().st_size
                    except OSError:
                        continue
                    if size > _MAX_ATTACHMENT_BYTES:
                        log_event(
                            self.logger,
                            "attachment_rejected",
                            level="warning",
                            name=name,
                            reason="attachment is too large",
                        )
                        continue
                    if expected_sha and not self._sha256_matches(candidate, expected_sha):
                        log_event(
                            self.logger,
                            "attachment_rejected",
                            level="warning",
                            name=name,
                            reason="sha256 mismatch",
                        )
                    continue
            url = str(attachment.get("url") or "")
            if url.startswith("file://"):
                source = Path(url[len("file://"):]).resolve()
                allowed_root = self.settings.attachments_dir.resolve()
                if not source.is_relative_to(allowed_root):
                    log_event(
                        self.logger,
                        "attachment_rejected",
                        level="warning",
                        name=name,
                        reason="file:// source is outside the attachments directory",
                    )
                    continue
                if source.is_file():
                    try:
                        size = source.stat().st_size
                    except OSError:
                        continue
                    if size > _MAX_ATTACHMENT_BYTES:
                        log_event(
                            self.logger,
                            "attachment_rejected",
                            level="warning",
                            name=name,
                            reason="attachment is too large",
                        )
                        continue
                    destination = workspace / name
                    if not destination.exists():
                        shutil.copy2(source, destination)
                    if expected_sha and not self._sha256_matches(destination, expected_sha):
                        destination.unlink(missing_ok=True)
                        log_event(
                            self.logger,
                            "attachment_rejected",
                            level="warning",
                            name=name,
                            reason="sha256 mismatch",
                        )
                continue
            if url.startswith(("http://", "https://")):
                if not self.settings.attachment_download_enabled:
                    log_event(
                        self.logger,
                        "attachment_skipped",
                        level="warning",
                        name=name,
                        reason="remote attachment download is disabled",
                    )
                    continue
                self._download_attachment(
                    url,
                    workspace / name,
                    expected_sha,
                    name,
                )

    def _download_attachment(
        self,
        url: str,
        destination: Path,
        expected_sha: str,
        name: str,
    ) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            log_event(
                self.logger,
                "attachment_rejected",
                level="warning",
                name=name,
                reason="invalid attachment URL",
            )
            return False
        allowed = {host.lower() for host in self.settings.attachment_allowed_hosts}
        if parsed.hostname.lower() not in allowed:
            log_event(
                self.logger,
                "attachment_rejected",
                level="warning",
                name=name,
                reason="attachment host is not in ATTACHMENT_ALLOWED_HOSTS",
            )
            return False
        data = bytearray()
        try:
            with httpx.stream(
                "GET",
                url,
                timeout=self.settings.attachment_timeout_seconds,
                follow_redirects=False,
            ) as response:
                if response.is_redirect:
                    raise ValueError("attachment redirect is not allowed")
                response.raise_for_status()
                content_length = response.headers.get("content-length")
                if content_length and int(content_length) > self.settings.attachment_max_bytes:
                    raise ValueError("attachment is too large")
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > self.settings.attachment_max_bytes:
                        raise ValueError("attachment is too large")
        except (httpx.HTTPError, ValueError) as exc:
            log_event(
                self.logger,
                "attachment_rejected",
                level="warning",
                name=name,
                reason=str(exc),
            )
            return False

        raw = bytes(data)
        if expected_sha:
            digest = hashlib.sha256(raw).hexdigest()
            if digest != expected_sha:
                log_event(
                    self.logger,
                    "attachment_rejected",
                    level="warning",
                    name=name,
                    reason="sha256 mismatch",
                )
                return False
        try:
            destination.write_bytes(raw)
        except OSError as exc:
            log_event(
                self.logger,
                "attachment_rejected",
                level="warning",
                name=name,
                reason=f"write failed: {exc}",
            )
            return False
        log_event(
            self.logger,
            "attachment_downloaded",
            name=name,
            bytes=len(raw),
        )
        return True

    def _list_workspace_files(self, workspace: Path) -> list[str]:
        files: list[str] = []
        for path in sorted(workspace.rglob("*")):
            if path.is_file() and not path.is_symlink():
                try:
                    files.append(path.relative_to(workspace).as_posix())
                except ValueError:
                    continue
            if len(files) >= 50:
                break
        return files

    def _valid_flag(self, flag: str, flag_format: str | None) -> tuple[bool, str]:
        if not flag:
            return False, "empty flag"
        if len(flag) > 256:
            return False, "flag is too long"
        if any(ord(char) < 32 for char in flag):
            return False, "flag contains control characters"
        if is_placeholder_flag(flag):
            return False, "flag is a placeholder, not a solved flag"
        if flag_format and "{" in flag_format and "}" in flag_format:
            prefix = flag_format.split("{", 1)[0]
            suffix = flag_format.split("}", 1)[1]
            if prefix and not flag.startswith(prefix):
                return False, f"flag does not start with {prefix!r}"
            if suffix and not flag.endswith(suffix):
                return False, f"flag does not end with {suffix!r}"
            if flag_format.rstrip().endswith("}") and not flag.endswith("}"):
                return False, "flag does not end with a closing brace"
            if flag.count("{") != 1 or flag.count("}") != 1:
                return False, "flag must contain exactly one brace pair"
            inner = flag.split("{", 1)[1].rsplit("}", 1)[0]
            if not inner:
                return False, "flag body is empty"
            return True, ""
        if not _FLAG_DEFAULT.fullmatch(flag):
            return False, "flag contains whitespace or invalid characters"
        return True, ""

    @staticmethod
    def _sha256_matches(path: Path, expected: str) -> bool:
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1_048_576), b""):
                    digest.update(chunk)
        except OSError:
            return False
        return digest.hexdigest() == expected

    @staticmethod
    def _last_raw_ref(observations: list[dict[str, Any]]) -> str | None:
        for observation in reversed(observations):
            ref = observation.get("raw_ref")
            if ref:
                return str(ref)
        return None

    @staticmethod
    def _fact_contains(state: AgentState, flag: str) -> bool:
        return any(flag in str(item.get("fact", "")) for item in state.confirmed_facts)

    def _summarize(self, state: AgentState, observations: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        if state.current_goal:
            parts.append(f"goal: {state.current_goal}")
        if state.plan:
            done = sum(
                1
                for step in state.plan
                if step.get("status") in {"done", "failed", "skipped"}
            )
            parts.append(f"plan: {done}/{len(state.plan)} steps finished")
        if state.confirmed_facts:
            parts.append("facts: " + "; ".join(str(item.get("fact", "")) for item in state.confirmed_facts[-3:]))
        if state.failed_directions:
            last = state.failed_directions[-1]
            parts.append(f"last failure: {last.get('direction')} - {last.get('reason')}")
        if state.reflections:
            parts.append("last reflection: " + state.reflections[-1][:300])
        if observations:
            parts.append("last observation: " + str(observations[-1].get("summary", ""))[:300])
        return " | ".join(parts)[:1600]

    def _message(self, state: AgentState, usage: Usage) -> str:
        if state.status == "gave_up":
            reason = state.failed_directions[-1].get("reason") if state.failed_directions else "budget exhausted"
            return f"gave_up: {reason}"
        if state.status == "solved":
            return "solved"
        return (
            f"in_progress: {usage.steps} steps, {usage.tool_calls} tool calls, "
            f"{len(state.confirmed_facts)} confirmed facts"
        )