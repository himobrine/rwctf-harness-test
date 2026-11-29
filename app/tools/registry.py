from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import yaml

try:  # POSIX resource limits; unavailable on non-POSIX test hosts.
    import resource
except ImportError:  # pragma: no cover
    resource = None  # type: ignore[assignment]

from app.core.deadline import DeadlineBudget
from app.core.logging import log_event
from app.core.evidence import EvidenceStore
from app.core.metrics import Metrics
from app.core.processes import ProcessTracker

_MAX_EVIDENCE_BYTES = 8 * 1024 * 1024
_FINDING_PATTERN = re.compile(
    r"(flag\{|password|passwd|secret|token|api[_-]?key|https?://|/bin/|ELF|SQL|debug)",
    re.IGNORECASE,
)


@dataclass
class ToolSpec:
    name: str
    enabled: bool
    description: str = ""
    builtin: bool = False
    timeout_ms: int = 30_000
    cache: bool = False
    network: bool = False
    max_output_bytes: int = 1_048_576
    max_input_bytes: int = 67_108_864
    args_schema: dict[str, Any] = field(default_factory=dict)
    egress: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ToolLimits:
    memory_mb: int = 512
    cpu_seconds: int = 60
    file_size_mb: int = 64
    nofile: int = 256


@dataclass
class ToolContext:
    match_id: str
    challenge_id: str
    workspace: Path
    target: dict[str, Any] | None = None
    deadline: DeadlineBudget | None = None


@dataclass
class ToolResult:
    status: str
    summary: str
    key_findings: list[str] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    raw_ref: str | None = None
    raw_bytes: int = 0
    truncated: bool = False
    duration_ms: int = 0
    cached: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "summary": self.summary,
            "key_findings": self.key_findings,
            "next_actions": self.next_actions,
            "raw_ref": self.raw_ref,
            "raw_bytes": self.raw_bytes,
            "truncated": self.truncated,
            "duration_ms": self.duration_ms,
            "cached": self.cached,
            "error": self.error,
        }


class ToolCache:
    def __init__(self, max_entries: int = 256, ttl_seconds: int = 300):
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._data: OrderedDict[str, tuple[float, ToolResult]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> ToolResult | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at < time.monotonic():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def put(self, key: str, value: ToolResult) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self.ttl_seconds, value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)


class ToolRegistry:
    """Policy-enforced tool execution.

    Every call goes through allowlist, argument schema, workspace path
    checks, timeout and output caps.  The model never gets a raw shell.
    """

    def __init__(
        self,
        config_path: Path | str,
        evidence: EvidenceStore,
        workspace_root: Path | str,
        *,
        logger: logging.Logger | None = None,
        process_tracker: ProcessTracker | None = None,
        limits: ToolLimits | None = None,
        metrics: Metrics | None = None,
        sandbox_backend: str = "local",
    ):
        self.config_path = Path(config_path)
        self.evidence = evidence
        self.workspace_root = Path(workspace_root)
        self.logger = logger or logging.getLogger("tools")
        self.process_tracker = process_tracker or ProcessTracker()
        self.limits = limits
        self.metrics = metrics
        self.sandbox_backend = sandbox_backend
        self.specs = self._load_specs()
        self._cache = ToolCache()
        self._handlers: dict[str, Callable[[dict[str, Any], ToolContext, ToolSpec], dict[str, Any]]] = {
            "file": self._tool_file,
            "strings": self._tool_strings,
            "read_file": self._tool_read_file,
            "read_evidence": self._tool_read_evidence,
            "python": self._tool_python,
            "curl": self._tool_curl,
            "nmap": self._tool_nmap,
        }

    def _load_specs(self) -> dict[str, ToolSpec]:
        if not self.config_path.exists():
            return {}
        raw = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
        default_policy = str(raw.get("default_policy", "deny")).lower()
        specs: dict[str, ToolSpec] = {}
        for name, data in (raw.get("tools") or {}).items():
            if not isinstance(data, dict):
                continue
            default_enabled = default_policy == "allow"
            specs[str(name)] = ToolSpec(
                name=str(name),
                enabled=bool(data.get("enabled", default_enabled)),
                description=str(data.get("description", "")),
                builtin=bool(data.get("builtin", False)),
                timeout_ms=int(data.get("timeout_ms", 30_000)),
                cache=bool(data.get("cache", False)),
                network=bool(data.get("network", False)),
                max_output_bytes=int(data.get("max_output_bytes", 1_048_576)),
                max_input_bytes=int(data.get("max_input_bytes", 67_108_864)),
                args_schema=dict(data.get("args_schema") or {}),
                egress=list(data.get("egress") or []),
            )
        return specs

    def available(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "args_schema": spec.args_schema,
                "timeout_ms": spec.timeout_ms,
                "network": spec.network,
            }
            for spec in sorted(self.specs.values(), key=lambda item: item.name)
            if spec.enabled
        ]

    def execute(
        self,
        name: str | None,
        args: dict[str, Any] | None,
        context: ToolContext,
    ) -> ToolResult:
        if not name:
            return self._denied("missing tool name", context=context)
        spec = self.specs.get(name)
        if spec is None:
            return self._denied(f"unknown tool: {name}", name, context=context)
        if not spec.enabled:
            return self._denied(f"tool disabled by policy: {name}", name, context=context)
        handler = self._handlers.get(name)
        if handler is None:
            return self._error(f"tool handler is not implemented: {name}", name)

        try:
            validated = self._validate_args(spec, args or {})
        except ValueError as exc:
            return self._error(f"invalid arguments: {exc}", name)

        if spec.network:
            allowed, reason = self._network_allowed(spec, context)
            if not allowed:
                return self._denied(reason, name, context=context)

        cache_key = ""
        if spec.cache:
            cache_key = json.dumps(
                {
                    "tool": name,
                    "args": validated,
                    "challenge": context.challenge_id,
                    "workspace": str(context.workspace),
                    "file_state": self._file_state(context, validated),
                },
                sort_keys=True,
                ensure_ascii=False,
            )
            cached = self._cache.get(cache_key)
            if cached is not None:
                result = replace(cached, cached=True)
                self._log_tool(context, name, result.status, 0, True)
                return result

        started = time.monotonic()
        try:
            raw = handler(validated, context, spec)
        except subprocess.TimeoutExpired:
            result = self._timeout(name, int((time.monotonic() - started) * 1000))
            self._log_tool(context, name, result.status, result.duration_ms)
            return result
        except FileNotFoundError as exc:
            result = self._error(f"executable not found: {exc}", name)
            self._log_tool(context, name, result.status, 0)
            return result
        except Exception as exc:  # noqa: BLE001 - tool failures are data
            result = self._error(f"tool failed: {exc}", name)
            self._log_tool(context, name, result.status, 0)
            return result

        duration_ms = int((time.monotonic() - started) * 1000)
        status = str(raw.get("status") or "ok")
        output = raw.get("output") or b""
        if isinstance(output, str):
            output = output.encode("utf-8", errors="replace")
        output = bytes(output)
        truncated = bool(raw.get("truncated", False))
        if len(output) > _MAX_EVIDENCE_BYTES:
            output = output[:_MAX_EVIDENCE_BYTES]
            truncated = True

        raw_ref = raw.get("raw_ref")
        if output and raw.get("save_raw", True):
            raw_ref = self.evidence.save(
                context.match_id,
                context.challenge_id,
                output,
                suffix=str(raw.get("suffix") or ".txt"),
            )

        summary = str(raw.get("summary") or "").strip()
        if not summary:
            summary = self._summarize(output, spec.max_output_bytes)
        key_findings = [str(item)[:1000] for item in (raw.get("key_findings") or [])][:20]
        next_actions = [str(item)[:500] for item in (raw.get("next_actions") or [])][:10]
        error = raw.get("error")
        if status == "error" and error and not summary:
            summary = str(error)

        result = ToolResult(
            status=status,
            summary=summary[:8000],
            key_findings=key_findings,
            next_actions=next_actions,
            raw_ref=raw_ref,
            raw_bytes=len(output),
            truncated=truncated,
            duration_ms=duration_ms,
            cached=False,
            error=str(error) if error else None,
        )
        if spec.cache and result.status == "ok":
            self._cache.put(cache_key, result)
        self._log_tool(context, name, result.status, result.duration_ms)
        return result

    def _validate_args(self, spec: ToolSpec, args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(args, dict):
            raise ValueError("args must be an object")
        schema = spec.args_schema or {}
        unknown = set(args) - set(schema)
        if unknown:
            raise ValueError(f"unknown arguments: {', '.join(sorted(unknown))}")

        normalized: dict[str, Any] = {}
        for key, rule in schema.items():
            rule = rule or {}
            present = key in args
            if not present:
                if "default" in rule:
                    normalized[key] = rule["default"]
                    continue
                if rule.get("required"):
                    raise ValueError(f"missing required argument: {key}")
                continue
            value = args[key]
            expected = str(rule.get("type", "string"))
            if expected == "string":
                if not isinstance(value, str):
                    raise ValueError(f"{key} must be a string")
                if "max_length" in rule and len(value) > int(rule["max_length"]):
                    raise ValueError(f"{key} exceeds max_length")
            elif expected == "integer":
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError(f"{key} must be an integer")
                if "min" in rule and value < int(rule["min"]):
                    raise ValueError(f"{key} is below min")
                if "max" in rule and value > int(rule["max"]):
                    raise ValueError(f"{key} is above max")
            elif expected == "number":
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{key} must be a number")
            elif expected == "boolean":
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be a boolean")
            else:
                raise ValueError(f"unsupported schema type for {key}: {expected}")
            if rule.get("enum") and value not in rule["enum"]:
                raise ValueError(f"{key} must be one of {rule['enum']}")
            normalized[key] = value
        return normalized

    def _network_allowed(self, spec: ToolSpec, context: ToolContext) -> tuple[bool, str]:
        if not spec.network:
            return True, ""
        if not context.target or not context.target.get("host"):
            return False, "network tool requires a challenge target"
        if spec.egress and "challenge_target" not in spec.egress:
            return False, "network tool egress policy does not allow the challenge target"
        return True, ""

    def _file_state(self, context: ToolContext, args: dict[str, Any]) -> dict[str, int] | None:
        raw_path = args.get("path")
        if not raw_path:
            return None
        try:
            workspace = context.workspace.resolve()
            candidate = (workspace / str(raw_path)).resolve()
            if not candidate.is_relative_to(workspace) or not candidate.is_file():
                return None
            stat = candidate.stat()
            return {
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
            }
        except OSError:
            return None

    def _resolve_workspace_path(self, raw_path: str, context: ToolContext) -> Path:
        if not raw_path or "\x00" in raw_path:
            raise ValueError("invalid path")
        candidate_input = Path(raw_path)
        if candidate_input.is_absolute():
            raise ValueError("absolute paths are not allowed")
        workspace = context.workspace.resolve()
        candidate = (workspace / candidate_input).resolve()
        if not candidate.is_relative_to(workspace):
            raise ValueError("path escapes the challenge workspace")
        if not candidate.exists():
            raise ValueError("path does not exist")
        if not candidate.is_file():
            raise ValueError("path is not a file")
        return candidate

    def _preexec_fn(self):
        if self.limits is None or resource is None:
            return None
        limits = self.limits

        def _apply() -> None:
            os.umask(0o077)
            memory = max(1, limits.memory_mb) * 1024 * 1024
            file_size = max(1, limits.file_size_mb) * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            except (ValueError, OSError):
                pass
            try:
                resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
            except (ValueError, OSError):
                pass
            try:
                cpu = max(1, limits.cpu_seconds)
                resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
            except (ValueError, OSError):
                pass
            try:
                resource.setrlimit(resource.RLIMIT_FSIZE, (file_size, file_size))
            except (ValueError, OSError):
                pass
            try:
                nofile = max(16, limits.nofile)
                resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
            except (ValueError, OSError):
                pass

        return _apply

    def _sandbox_argv(
        self,
        argv: list[str],
        context: ToolContext,
        spec: ToolSpec,
    ) -> list[str]:
        if self.sandbox_backend != "bwrap":
            return argv
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise RuntimeError("sandbox_backend=bwrap but bwrap is not installed")
        workspace = str(context.workspace.resolve())
        mapped: list[str] = []
        for item in argv:
            if item == workspace:
                mapped.append("/workspace")
            elif item.startswith(workspace + os.sep):
                mapped.append("/workspace/" + item[len(workspace) + 1:])
            else:
                mapped.append(item)
        command = [
            bwrap,
            "--die-with-parent",
            "--new-session",
            "--unshare-all",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--cap-drop",
            "ALL",
        ]
        for path in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc"):
            if Path(path).exists():
                command.extend(["--ro-bind", path, path])
        command.extend(
            [
                "--bind",
                workspace,
                "/workspace",
                "--chdir",
                "/workspace",
            ]
        )
        if spec.network:
            command.append("--share-net")
        command.append("--")
        command.extend(mapped)
        return command

    def _run(
        self,
        argv: list[str],
        context: ToolContext,
        spec: ToolSpec,
    ) -> tuple[str, bytes]:
        argv = self._sandbox_argv(argv, context, spec)
        timeout_ms = spec.timeout_ms
        if context.deadline is not None:
            timeout_ms = context.deadline.tool_timeout_ms(timeout_ms)
        timeout_seconds = max(0.1, timeout_ms / 1000.0)
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(context.workspace),
            "TMPDIR": str(context.workspace),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        proc = subprocess.Popen(
            argv,
            cwd=str(context.workspace),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=self._preexec_fn(),
        )
        self.process_tracker.register(proc.pid, context.match_id, context.challenge_id)
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            self._terminate_process_group(proc)
            raise
        finally:
            self.process_tracker.unregister(proc.pid)
        output = stdout or b""
        if stderr:
            output += b"\n[stderr]\n" + stderr
        status = "ok" if proc.returncode == 0 else "error"
        return status, output

    @staticmethod
    def _terminate_process_group(proc: subprocess.Popen) -> None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass

    def _tool_file(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        path = self._resolve_workspace_path(args["path"], context)
        self._check_input_size(path, spec)
        status, output = self._run(["file", "-b", str(path)], context, spec)
        text = output.decode("utf-8", errors="replace").strip()
        return {
            "status": status,
            "output": output,
            "summary": text[:4000] or "no output",
            "key_findings": [text[:500]] if text else [],
            "next_actions": ["extract strings", "read raw evidence if output was truncated"],
        }

    def _tool_strings(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        path = self._resolve_workspace_path(args["path"], context)
        self._check_input_size(path, spec)
        min_len = int(args.get("min_len", 4))
        status, output = self._run(
            ["strings", "-n", str(min_len), str(path)],
            context,
            spec,
        )
        text = output.decode("utf-8", errors="replace")
        lines = text.splitlines()
        findings = [line for line in lines if _FINDING_PATTERN.search(line)][:20]
        summary = "\n".join(lines[:30])[:6000]
        return {
            "status": status,
            "output": output,
            "summary": summary or "no printable strings",
            "key_findings": findings,
            "next_actions": ["read_evidence for the full string dump", "submit a flag only if evidence-backed"],
        }

    def _tool_read_file(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        path = self._resolve_workspace_path(args["path"], context)
        self._check_input_size(path, spec)
        offset = int(args.get("offset", 0))
        limit = int(args.get("limit", 65536))
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(limit)
        text = data.decode("utf-8", errors="replace")
        findings = [line for line in text.splitlines() if _FINDING_PATTERN.search(line)][:20]
        return {
            "status": "ok",
            "output": data,
            "summary": text[:6000],
            "key_findings": findings,
            "next_actions": ["continue analysis or submit an evidence-backed flag"],
        }

    def _tool_read_evidence(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        ref = str(args["ref"])
        offset = int(args.get("offset", 0))
        limit = int(args.get("limit", 65536))
        data = self.evidence.read(ref, offset=offset, limit=limit)
        text = data.decode("utf-8", errors="replace")
        findings = [line for line in text.splitlines() if _FINDING_PATTERN.search(line)][:20]
        return {
            "status": "ok",
            "output": data,
            "save_raw": False,
            "raw_ref": ref,
            "summary": text[:6000],
            "key_findings": findings,
            "next_actions": ["continue analysis or submit an evidence-backed flag"],
        }

    def _tool_python(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        code = str(args["code"])
        status, output = self._run(["python3", "-I", "-c", code], context, spec)
        text = output.decode("utf-8", errors="replace")
        return {
            "status": status,
            "output": output,
            "summary": text[:6000] or "no output",
            "key_findings": [line for line in text.splitlines() if _FINDING_PATTERN.search(line)][:20],
            "next_actions": [],
        }

    def _tool_curl(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        url = str(args["url"])
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("only http/https URLs are allowed")
        target_host = str((context.target or {}).get("host", ""))
        if not target_host or parsed.hostname != target_host:
            raise ValueError("URL host does not match the challenge target")
        timeout_ms = spec.timeout_ms
        if context.deadline is not None:
            timeout_ms = context.deadline.tool_timeout_ms(timeout_ms)
        status, output = self._run(
            [
                "curl",
                "-sS",
                "--proto",
                "=http,https",
                "--proto-redir",
                "=http,https",
                "--max-redirs",
                "0",
                "--max-time",
                str(max(1, timeout_ms // 1000)),
                url,
            ],
            context,
            spec,
        )
        text = output.decode("utf-8", errors="replace")
        return {
            "status": status,
            "output": output,
            "summary": text[:6000] or "no response body",
            "key_findings": [line for line in text.splitlines() if _FINDING_PATTERN.search(line)][:20],
            "next_actions": [],
        }

    def _tool_nmap(self, args: dict[str, Any], context: ToolContext, spec: ToolSpec) -> dict[str, Any]:
        target = str(args["target"])
        target_host = str((context.target or {}).get("host", ""))
        if not target_host or target != target_host:
            raise ValueError("scan target does not match the challenge target")
        ports = str(args.get("ports", "1-1000"))
        status, output = self._run(
            ["nmap", "-Pn", "-p", ports, target],
            context,
            spec,
        )
        text = output.decode("utf-8", errors="replace")
        return {
            "status": status,
            "output": output,
            "summary": text[:6000] or "no output",
            "key_findings": [line for line in text.splitlines() if _FINDING_PATTERN.search(line)][:20],
            "next_actions": [],
        }

    def _check_input_size(self, path: Path, spec: ToolSpec) -> None:
        size = path.stat().st_size
        if size > spec.max_input_bytes:
            raise ValueError(f"input file is too large: {size} bytes")

    def _summarize(self, output: bytes, limit: int) -> str:
        text = output[:limit].decode("utf-8", errors="replace")
        return text[:6000]

    def _log_tool(
        self,
        context: ToolContext,
        name: str,
        status: str,
        duration_ms: int = 0,
        cached: bool = False,
    ) -> None:
        log_event(
            self.logger,
            "tool_call",
            match_id=context.match_id,
            challenge_id=context.challenge_id,
            tool=name,
            status=status,
            duration_ms=duration_ms,
            cached=cached,
        )
        if self.metrics is not None:
            self.metrics.inc(
                "tool_calls_total",
                tool=name,
                status=status,
                cached=str(bool(cached)).lower(),
            )
            self.metrics.observe("tool_latency", duration_ms, tool=name)

    def _denied(
        self,
        reason: str,
        tool: str | None = None,
        *,
        context: ToolContext | None = None,
    ) -> ToolResult:
        log_event(
            self.logger,
            "tool_denied",
            level="warning",
            match_id=context.match_id if context else None,
            challenge_id=context.challenge_id if context else None,
            tool=tool,
            reason=reason,
        )
        if self.metrics is not None:
            self.metrics.inc(
                "tool_calls_total",
                tool=tool or "unknown",
                status="denied",
                cached="false",
            )
        return ToolResult(
            status="denied",
            summary=reason,
            error=reason,
        )

    def _error(self, reason: str, tool: str | None = None) -> ToolResult:
        return ToolResult(
            status="error",
            summary=reason,
            error=reason,
        )

    def _timeout(self, tool: str, duration_ms: int) -> ToolResult:
        reason = f"tool timed out: {tool}"
        return ToolResult(
            status="timeout",
            summary=reason,
            duration_ms=duration_ms,
            error=reason,
        )