from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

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
_SOURCE_EXTENSIONS = {
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".py",
    ".php",
    ".js",
    ".ts",
    ".rb",
    ".go",
    ".rs",
    ".java",
    ".sh",
}
_ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico"}
_PCAP_EXTENSIONS = {".pcap", ".pcapng"}

_WEB_PATHS = [
    "",
    "robots.txt",
    ".git/HEAD",
    "flag",
    "flag.txt",
    "debug",
    "admin/",
    "api",
    "api/",
    "health",
    "healthz",
    "status",
    "login",
    "console",
    "index.php",
    "server-status",
    "swagger",
    "openapi.json",
]


def action_signature(tool: str | None, args: dict[str, Any] | None) -> str:
    return f"{tool or ''}:" + json.dumps(args or {}, sort_keys=True, ensure_ascii=False)


def _step_id(prefix: str, signature: str) -> str:
    digest = hashlib.sha1(signature.encode("utf-8", "replace")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def _python_step(code: str, goal: str) -> dict[str, Any]:
    return {
        "goal": goal,
        "tool": "python",
        "args": {"code": code},
    }


def _inspect_script(path: str, type_hint: str) -> str:
    """One python step that gathers the cheap static facts for a file."""
    lowered = type_hint.lower()
    is_elf = (
        "elf" in lowered
        or path.lower().endswith((".elf", ".so", ".out", ".bin"))
        or (not type_hint and "text" not in lowered)
    )
    commands = [
        ["file", "-b", path],
        ["checksec", "--file=" + path],
        ["readelf", "-h", path],
        ["binwalk", path],
        ["exiftool", path],
    ]
    if is_elf:
        commands.extend(
            [
                ["readelf", "-l", path],
                ["readelf", "-s", path],
                ["objdump", "-d", path],
                ["nm", "-D", path],
                ["strings", "-n", "8", path],
            ]
        )
    return f"""
import json, subprocess
path = {path!r}
commands = {commands!r}
out = {{}}
for command in commands:
    key = command[0] + " " + " ".join(command[1:2])
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=12,
            errors="replace",
        )
        text = (result.stdout or "") + (result.stderr or "")
        out[key] = text[:2500]
    except Exception as exc:
        out[key] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(out, indent=1)[:14000])
""".strip()


def _grep_script(path: str) -> str:
    return f"""
import re
path = {path!r}
pattern = re.compile(
    r"gets|strcpy|strcat|sprintf|snprintf|system|popen|exec|scanf|memcpy|"
    r"printf|flag|password|passwd|secret|token|api[_-]?key|admin|debug",
    re.IGNORECASE,
)
try:
    with open(path, "r", errors="replace") as handle:
        data = handle.read(500000)
except Exception as exc:
    print(type(exc).__name__ + ": " + str(exc))
    raise SystemExit(0)
hits = []
for number, line in enumerate(data.splitlines(), 1):
    if pattern.search(line):
        hits.append(f"{{number}}: {{line[:300]}}")
print("\\n".join(hits[:250]) or "no suspicious source lines")
""".strip()


def _archive_script(path: str) -> str:
    return f"""
import json, os, tarfile, zipfile
path = {path!r}
listing = []
try:
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            listing = archive.namelist()[:300]
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as archive:
            listing = archive.getnames()[:300]
    else:
        listing = ["not a zip/tar archive; use file/binwalk output"]
except Exception as exc:
    listing = [type(exc).__name__ + ": " + str(exc)]
print(json.dumps({{"entries": listing}}, indent=1)[:12000])
""".strip()


def _image_script(path: str) -> str:
    return f"""
import json, subprocess
path = {path!r}
out = {{}}
for command in (
    ["exiftool", path],
    ["binwalk", path],
    ["zsteg", "-a", path],
    ["steghide", "info", "-sf", path, "-p", ""],
):
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=15,
            errors="replace",
        )
        out[command[0]] = ((result.stdout or "") + (result.stderr or ""))[:2500]
    except Exception as exc:
        out[command[0]] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(out, indent=1)[:14000])
""".strip()


def _pcap_script(path: str) -> str:
    return f"""
import json, subprocess
path = {path!r}
out = {{}}
for command in (["strings", "-n", "6", path], ["tshark", "-r", path, "-q", "-z", "io,phs"]):
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=20,
            errors="replace",
        )
        out[command[0]] = ((result.stdout or "") + (result.stderr or ""))[:6000]
    except Exception as exc:
        out[command[0]] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(out, indent=1)[:14000])
""".strip()


class AutonomousController:
    """Rule-based autonomy used when no LLM is configured.

    It builds successive waves of evidence-producing steps over the challenge
    workspace and target.  When a wave is exhausted it plans the next one;
    only a real wall-clock/deadline stop ends the challenge.  A ``give_up``
    decision from this controller therefore never means "the model thinks it
    is done" -- the loop keeps the challenge alive until the budget is gone.
    """

    def __init__(self, max_files: int = 16, max_steps_per_wave: int = 40):
        self.max_files = max_files
        self.max_steps_per_wave = max_steps_per_wave

    def ensure_plan(
        self,
        state: AgentState,
        workspace_files: list[str],
        target: dict[str, Any] | None = None,
        category: str = "",
        *,
        force: bool = False,
    ) -> int:
        """Add the next wave of unique steps.  Returns the number added."""
        state.mark_discovered(workspace_files)
        if not force and any(
            step.get("status") in {"pending", "active"} for step in state.plan
        ):
            return 0

        state.compact_plan()
        existing = {
            action_signature(step.get("tool"), step.get("args"))
            for step in state.plan
        }
        attempted = set(state.action_counts)

        def take(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
            chosen: list[dict[str, Any]] = []
            for step in candidates:
                signature = action_signature(step.get("tool"), step.get("args"))
                if signature in existing or signature in attempted:
                    continue
                existing.add(signature)
                step["id"] = _step_id(str(step.get("tool") or "step"), signature)
                chosen.append(step)
                if len(chosen) >= self.max_steps_per_wave:
                    break
            return chosen

        # First do one cheap pass over every file.  Only after that wave is
        # consumed do we spend time on binaries, archives and target probes.
        new_steps = take(self._recon_steps(workspace_files, target))
        if not new_steps:
            new_steps = take(self._deep_steps(state, workspace_files, category))

        if not new_steps:
            state.current_goal = (
                "no new autonomous steps; holding the environment until the "
                "wall-clock budget is exhausted"
            )
            state.strategy = "blocked"
            state.record_reflection(
                "autonomous planner has no new unique steps; waiting for deadline"
            )
            return 0

        state.set_plan(state.plan + new_steps)
        state.current_goal = "inspect challenge files and target"
        has_files = any(path for path in workspace_files)
        has_target = bool(target)
        if has_files and has_target:
            state.strategy = "web+file"
        elif has_target:
            state.strategy = "web"
        elif has_files:
            state.strategy = "recon"
        else:
            state.strategy = "blocked"
        state.record_reflection(
            f"built autonomous plan with {len(new_steps)} new steps"
        )
        return len(new_steps)

    def _recon_steps(
        self,
        workspace_files: list[str],
        target: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        files = [path for path in workspace_files if path][: self.max_files]
        steps: list[dict[str, Any]] = []
        for path in files:
            steps.append(
                {
                    "goal": f"identify file type for {path}",
                    "tool": "file",
                    "args": {"path": path},
                }
            )
            suffix = Path(path).suffix.lower()
            if suffix in _TEXT_EXTENSIONS:
                steps.append(
                    {
                        "goal": f"read text content of {path}",
                        "tool": "read_file",
                        "args": {"path": path, "limit": 65536},
                    }
                )
            steps.append(
                {
                    "goal": f"extract printable strings from {path}",
                    "tool": "strings",
                    "args": {"path": path, "min_len": 4},
                }
            )
        steps.extend(self._target_steps(target))
        return steps

    def _deep_steps(
        self,
        state: AgentState,
        workspace_files: list[str],
        category: str,
    ) -> list[dict[str, Any]]:
        files = [path for path in workspace_files if path][: self.max_files]
        steps: list[dict[str, Any]] = []
        for path in files:
            suffix = Path(path).suffix.lower()
            type_hint = state.file_types.get(path, "")
            lowered = type_hint.lower()
            steps.append(
                _python_step(
                    _inspect_script(path, type_hint),
                    f"deep static inspection of {path}",
                )
            )
            if "text" in lowered and suffix not in _TEXT_EXTENSIONS:
                steps.append(
                    {
                        "goal": f"read text content of {path}",
                        "tool": "read_file",
                        "args": {"path": path, "limit": 65536},
                    }
                )
            if suffix in _SOURCE_EXTENSIONS or "text" in lowered:
                steps.append(
                    _python_step(
                        _grep_script(path),
                        f"grep dangerous patterns in {path}",
                    )
                )
            if (
                suffix in _ARCHIVE_EXTENSIONS
                or "archive" in lowered
                or "compress" in lowered
            ):
                steps.append(
                    _python_step(
                        _archive_script(path),
                        f"list archive entries in {path}",
                    )
                )
            if suffix in _IMAGE_EXTENSIONS or "image" in lowered:
                steps.append(
                    _python_step(
                        _image_script(path),
                        f"inspect image metadata/stego in {path}",
                    )
                )
            if suffix in _PCAP_EXTENSIONS or "pcap" in lowered:
                steps.append(
                    _python_step(
                        _pcap_script(path),
                        f"inspect packet capture {path}",
                    )
                )

        lowered_category = category.lower()
        if any(token in lowered_category for token in ("pwn", "rev", "reverse")):
            for path in files[:4]:
                steps.append(
                    {
                        "goal": f"second-pass disassembly of {path}",
                        "tool": "python",
                        "args": {
                            "code": (
                                "import subprocess\n"
                                f"path={path!r}\n"
                                "for cmd in (['objdump','-M','intel','-d',path],"
                                " ['readelf','-r',path], ['strings','-n','4',path]):\n"
                                "    try:\n"
                                "        r=subprocess.run(cmd,capture_output=True,text=True,timeout=15)\n"
                                "        print('##',' '.join(cmd[:2]));print((r.stdout or r.stderr)[:4000])\n"
                                "    except Exception as e: print(type(e).__name__,e)\n"
                            )
                        },
                    }
                )
        return steps

    @staticmethod
    def _target_steps(target: dict[str, Any] | None) -> list[dict[str, Any]]:
        if not target:
            return []
        url = str(target.get("url") or "").strip()
        host = str(target.get("host") or target.get("ip") or "").strip()
        port = target.get("port")
        if not host and url:
            parsed = urlparse(url)
            host = parsed.hostname or ""
            port = parsed.port or port
        if not url and host:
            url = f"http://{host}:{port or 80}/"
        if not url:
            return []

        steps: list[dict[str, Any]] = []
        base = url.rstrip("/") + "/"
        for index, path in enumerate(_WEB_PATHS):
            steps.append(
                {
                    "goal": f"probe {urljoin(base, path)}",
                    "tool": "curl",
                    "args": {"url": urljoin(base, path)},
                }
            )
        if host:
            ports = str(port) if port else "1-1000"
            steps.append(
                {
                    "goal": f"scan {host} ports {ports}",
                    "tool": "nmap",
                    "args": {"target": host, "ports": ports},
                }
            )
            if ports != "1-1000":
                steps.append(
                    {
                        "goal": f"scan {host} common ports",
                        "tool": "nmap",
                        "args": {"target": host, "ports": "1-1000"},
                    }
                )
        return steps

    def next_decision(
        self,
        state: AgentState,
        observations: list[dict[str, Any]],
        target: dict[str, Any] | None = None,
        category: str = "",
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
                added = self.ensure_plan(
                    state,
                    list(state.discovered_files),
                    target,
                    category,
                )
                if added:
                    continue
                return Decision(
                    action="continue",
                    reason="autonomous plan exhausted; waiting for wall clock",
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

        return Decision(
            action="continue",
            reason="autonomous plan exhausted; waiting for wall clock",
        )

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
            if path and tool in {"file", "strings", "read_file", "python"}:
                state.mark_analyzed(path)
            if path and tool == "file" and summary:
                state.file_types[path] = summary[:300]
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