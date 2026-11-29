from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from app.agent.flags import is_placeholder_flag
from app.core.state import AgentState
from app.models.base import Decision

_FLAG_PATTERN = re.compile(r"[A-Za-z0-9_]+\{[^{}\s]{1,200}\}")
_TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".py",
    ".json",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".htm",
    ".js",
    ".ts",
    ".php",
    ".csv",
    ".log",
    ".ini",
    ".conf",
    ".cfg",
    ".sh",
    ".c",
    ".h",
    ".cpp",
    ".java",
    ".go",
    ".rs",
    ".rb",
}


def action_signature(tool: str | None, args: dict[str, Any] | None) -> str:
    return f"{tool or ''}:" + json.dumps(args or {}, sort_keys=True, ensure_ascii=False)


class AutonomousController:
    """Rule-based autonomy used when no LLM is configured.

    It builds a plan over the challenge workspace, executes one step at a
    time, records reflections, skips repeated actions, and auto-submits a
    flag-shaped value as soon as an evidence-backed observation contains one.
    The same reflection/plan semantics are used with an LLM, so a real model
    benefits from the loop even if it only returns a single Decision.
    """

    def __init__(self, max_files: int = 8):
        self.max_files = max_files

    def ensure_plan(
        self,
        state: AgentState,
        workspace_files: list[str],
        target: dict[str, Any] | None = None,
    ) -> None:
        state.mark_discovered(workspace_files)
        known = set(state.discovered_files)
        files = [path for path in workspace_files if path in known][: self.max_files]
        has_open_steps = any(
            step.get("status") in {"pending", "active"} for step in state.plan
        )
        if state.plan and has_open_steps:
            return
        planned_paths = {
            str(step.get("args", {}).get("path"))
            for step in state.plan
            if step.get("tool") in {"file", "strings", "read_file"}
        }
        new_files = [path for path in files if path not in planned_paths]
        has_web_steps = any(step.get("tool") == "curl" for step in state.plan)
        web_steps = [] if has_web_steps else self._target_steps(
            target,
            offset=len(state.plan) + len(new_files) * 3,
        )
        if not new_files and not web_steps:
            if not state.plan:
                state.current_goal = "no workspace files or target to inspect"
                state.strategy = "blocked"
                state.record_reflection("no workspace files or target to inspect")
            return

        steps: list[dict[str, Any]] = []
        for index, path in enumerate(new_files):
            suffix = Path(path).suffix.lower()
            steps.append(
                {
                    "id": f"file-{index}-{len(state.plan)}",
                    "goal": f"identify file type for {path}",
                    "tool": "file",
                    "args": {"path": path},
                }
            )
            if suffix in _TEXT_EXTENSIONS:
                steps.append(
                    {
                        "id": f"read-{index}-{len(state.plan)}",
                        "goal": f"read text content of {path}",
                        "tool": "read_file",
                        "args": {"path": path, "limit": 65536},
                    }
                )
            steps.append(
                {
                    "id": f"strings-{index}-{len(state.plan)}",
                    "goal": f"extract printable strings from {path}",
                    "tool": "strings",
                    "args": {"path": path, "min_len": 4},
                }
            )
        steps.extend(web_steps)

        state.set_plan(state.plan + steps)
        state.current_goal = "inspect challenge files and target"
        state.strategy = "web+file" if web_steps and new_files else (
            "web" if web_steps else "recon"
        )
        state.record_reflection(
            f"built autonomous plan with {len(steps)} new steps "
            f"({len(new_files)} files, {len(web_steps)} web probes)"
        )

    @staticmethod
    def _target_steps(
        target: dict[str, Any] | None,
        *,
        offset: int,
    ) -> list[dict[str, Any]]:
        if not target:
            return []
        url = str(target.get("url") or "").strip()
        host = str(target.get("host") or target.get("ip") or "").strip()
        if not url and host:
            port = target.get("port") or 80
            url = f"http://{host}:{port}/"
        if not url:
            return []
        base = url.rstrip("/") + "/"
        paths = ["", "robots.txt", ".git/HEAD", "flag", "flag.txt", "debug", "admin/"]
        steps: list[dict[str, Any]] = []
        for index, path in enumerate(paths):
            steps.append(
                {
                    "id": f"web-{offset}-{index}",
                    "goal": f"probe {urljoin(base, path)}",
                    "tool": "curl",
                    "args": {"url": urljoin(base, path)},
                }
            )
        return steps

    def next_decision(
        self,
        state: AgentState,
        observations: list[dict[str, Any]],
    ) -> Decision:
        if state.pending_flag:
            if state.pending_flag in state.rejected_flags:
                state.clear_pending_flag()
            else:
                return Decision(
                    action="submit_flag",
                    flag=state.pending_flag,
                    confidence=state.pending_flag_confidence or 0.8,
                    evidence_ref=state.pending_flag_evidence_ref,
                    reason="auto-submit evidence-backed flag",
                )

        # If a model/observer already surfaced a flag, submit it before
        # spending more budget on exploration.
        for observation in reversed(observations[-5:]):
            flag = self._flag_from_observation(observation, state)
            if flag:
                state.set_pending_flag(
                    flag,
                    observation.get("raw_ref"),
                    confidence=0.8,
                )
                return Decision(
                    action="submit_flag",
                    flag=flag,
                    confidence=0.8,
                    evidence_ref=observation.get("raw_ref"),
                    reason="flag-shaped value found in an observation",
                )

        for _ in range(len(state.plan) + 1):
            step = state.next_plan_step()
            if step is None:
                return Decision(
                    action="give_up",
                    reason="autonomous plan exhausted",
                )
            signature = action_signature(step.get("tool"), step.get("args"))
            if state.action_counts.get(signature, 0) >= 2:
                state.complete_plan_step(
                    str(step.get("id")),
                    "skipped",
                    "repeated action without progress",
                )
                state.record_reflection(
                    f"skipped repeated plan step {step.get('tool')} {step.get('args')}"
                )
                continue
            return Decision(
                action="tool_call",
                tool=str(step.get("tool") or ""),
                args=dict(step.get("args") or {}),
                reason=str(step.get("goal") or ""),
            )

        return Decision(action="give_up", reason="autonomous plan exhausted")

    def skip_matching_step(
        self,
        state: AgentState,
        tool: str | None,
        args: dict[str, Any] | None,
        reason: str,
    ) -> None:
        signature = action_signature(tool, args)
        for step in state.plan:
            if step.get("status") not in {"active", "pending"}:
                continue
            if action_signature(step.get("tool"), step.get("args")) == signature:
                state.complete_plan_step(
                    str(step.get("id")),
                    "skipped",
                    reason,
                )
                state.record_reflection(f"skipped {tool}: {reason}")
                return

    def reflect(
        self,
        state: AgentState,
        decision: Decision,
        observation: dict[str, Any],
    ) -> None:
        if decision.action != "tool_call":
            return
        status = str(observation.get("status") or "")
        summary = str(observation.get("summary") or "")
        tool = str(observation.get("tool") or decision.tool or "")
        args = observation.get("args") or {}
        path = str(args.get("path") or "")

        decision_signature = action_signature(decision.tool, decision.args)
        active = next(
            (
                step
                for step in state.plan
                if step.get("status") == "active"
                and action_signature(step.get("tool"), step.get("args"))
                == decision_signature
            ),
            None,
        )
        if status == "ok":
            if active is not None:
                state.complete_plan_step(
                    str(active.get("id")),
                    "done",
                    summary[:200],
                )
            if path and tool in {"file", "strings", "read_file"}:
                state.mark_analyzed(path)
            if summary:
                # A completed exploration step is forward progress even
                # when it produces no flag-shaped finding.
                state.no_progress_steps = 0
            state.record_reflection(f"{tool} succeeded: {summary[:240]}")
            flag = self._flag_from_observation(observation, state)
            if flag:
                state.set_pending_flag(flag, observation.get("raw_ref"), 0.8)
                state.current_goal = "submit discovered flag"
                state.strategy = "submit"
                state.record_reflection(f"flag-shaped value discovered via {tool}")
        else:
            if active is not None:
                state.complete_plan_step(
                    str(active.get("id")),
                    "failed",
                    summary[:200],
                )
                # The plan advanced to a new direction, which is useful
                # information even though this particular tool failed.
                state.no_progress_steps = 0
            state.record_failure(tool or "tool", summary or status)
            state.record_reflection(f"{tool} {status}: {summary[:240]}")
            # A missing/unreadable file does not need subsequent
            # strings/read_file attempts on the same path.
            if path and tool == "file":
                for step in state.plan:
                    if (
                        step.get("status") == "pending"
                        and str(step.get("args", {}).get("path")) == path
                    ):
                        state.complete_plan_step(
                            str(step.get("id")),
                            "skipped",
                            "file identification failed",
                        )

    @staticmethod
    def _flag_from_observation(
        observation: dict[str, Any],
        state: AgentState,
    ) -> str | None:
        candidates = [str(observation.get("summary") or "")]
        candidates.extend(str(item) for item in (observation.get("key_findings") or []))
        for candidate in candidates:
            for flag in _FLAG_PATTERN.findall(candidate):
                if flag in state.rejected_flags:
                    continue
                if is_placeholder_flag(flag):
                    continue
                return flag
        return None