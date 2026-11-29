from __future__ import annotations

import argparse
import atexit
import base64
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

from app.arena.client import (
    ArenaAuthError,
    ArenaChallenge,
    ArenaClient,
    ArenaError,
    _parse_target,
)

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def safe_component(value: str) -> str:
    cleaned = _SAFE.sub("_", value)[:80]
    return cleaned or "unknown"


def extract_target(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        for key in (
            "target",
            "environment",
            "env",
            "container_addr",
            "containerAddr",
            "address",
            "endpoint",
            "url",
            "host",
            "ip",
        ):
            value = payload.get(key)
            if value:
                if isinstance(value, list):
                    for item in value:
                        target = _parse_target(item) or extract_target(item)
                        if target:
                            return target
                    continue
                target = _parse_target(value)
                if target:
                    return target
        for value in payload.values():
            if isinstance(value, dict):
                target = extract_target(value)
                if target:
                    return target
    return None


def arena_error_text(exc: ArenaError) -> str:
    return f"HTTP {exc.status_code}: {exc.message}" if exc.status_code else exc.message


_PENDING_STATES = {"pending", "starting", "creating", "queued"}


def start_challenge(
    arena: ArenaClient,
    code: str,
    *,
    attempts: int = 4,
    delay: float = 2.0,
) -> dict[str, Any]:
    """Start a challenge, tolerating pending containers and transient 503s."""
    last_error: ArenaError | None = None
    payload: dict[str, Any] = {}
    for attempt in range(attempts):
        try:
            payload = arena.start(code)
        except ArenaError as exc:
            last_error = exc
            transient = exc.status_code in {429, 503} or (
                (exc.code or "").lower() == "resource_unavailable"
            )
            if transient and attempt + 1 < attempts:
                time.sleep(delay)
                continue
            raise
        state = str(
            payload.get("container_status") or payload.get("status") or ""
        ).lower()
        if state in _PENDING_STATES and attempt + 1 < attempts:
            time.sleep(delay)
            continue
        return payload
    if last_error is not None:
        raise last_error
    return payload


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "done", "completed"}


def flag_completed(payload: dict[str, Any] | None, challenge: ArenaChallenge) -> bool:
    if not payload:
        return False
    if _truthy(payload.get("is_completed")) or _truthy(payload.get("completed")):
        return True
    total = payload.get("total_flag_count")
    correct = payload.get("correct_flag_count")
    if isinstance(total, int) and isinstance(correct, int) and total > 0:
        return correct >= total
    return challenge.flag_count <= 1 and _truthy(payload.get("correct"))


def time_budget_exhausted(args: argparse.Namespace, started_at: float) -> bool:
    budget = getattr(args, "max_seconds", 0) or 0
    return budget > 0 and (time.monotonic() - started_at) >= budget


def cleanup_session(args: argparse.Namespace) -> None:
    if args.stop_wireguard:
        subprocess.run(
            ["wg-quick", "down", args.wireguard_interface],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if args.stop_agent_pid_file:
        try:
            pid = int(Path(args.stop_agent_pid_file).read_text().strip())
            os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError):
            pass


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Solve a Cyber Arena local-Agent attempt through the local harness endpoint.",
    )
    parser.add_argument(
        "--base-url",
        default=(
            os.getenv("ARENA_SOLVER_BASE_URL", "")
            or os.getenv("BENCHMARK_BASE_URL", "")
        ),
    )
    parser.add_argument(
        "--token",
        default=(
            os.getenv("ARENA_SOLVER_TOKEN", "")
            or os.getenv("BENCHMARK_TOKEN", "")
        ),
    )
    parser.add_argument("--token-file", default="")
    parser.add_argument("--proxy", default=os.getenv("ARENA_PROXY", ""))
    parser.add_argument("--local-agent", default="http://127.0.0.1:8000")
    parser.add_argument("--local-token", default=os.getenv("LOCAL_AGENT_TOKEN", ""))
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parents[1] / "data"))
    parser.add_argument(
        "--match-id",
        default=f"arena-{int(time.time())}",
        help="stable id for this run; use a new value for a fresh run",
    )
    parser.add_argument("--challenge", action="append", default=[])
    parser.add_argument(
        "--poc-dir",
        default="",
        help="submit prebuilt PoC files named <unique_code>.<ext> instead of using the local agent",
    )
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=float(os.getenv("MAX_RUN_SECONDS", "19800") or 0),
        help="overall wall-clock budget for the attempt (0 disables)",
    )
    parser.add_argument("--deadline-ms", type=int, default=60_000)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--show-help", action="store_true")
    parser.add_argument("--no-finish", action="store_true")
    parser.add_argument(
        "--keep-env",
        action="store_true",
        help="do not close a challenge environment after processing it",
    )
    parser.add_argument(
        "--stop-wireguard",
        action="store_true",
        help="run wg-quick down on exit",
    )
    parser.add_argument("--wireguard-interface", default="arena")
    parser.add_argument(
        "--stop-agent-pid-file",
        default="",
        help="optional pid file for the local uvicorn process to stop on exit",
    )
    args = parser.parse_args()
    started_at = time.monotonic()
    atexit.register(cleanup_session, args)

    token = args.token
    if not token and args.token_file:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    if not args.base_url or not token:
        print(
            "missing ARENA_SOLVER_BASE_URL or ARENA_SOLVER_TOKEN "
            "(or --token-file)",
            file=sys.stderr,
        )
        return 2

    local_headers = {"Content-Type": "application/json"}
    if args.local_token:
        local_headers["Authorization"] = f"Bearer {args.local_token}"

    try:
        health = httpx.get(f"{args.local_agent}/healthz", timeout=5.0)
        health.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"local agent is not reachable: {exc}", file=sys.stderr)
        return 2

    data_dir = Path(args.data_dir).resolve()
    workspace_root = data_dir / "workspaces" / safe_component(args.match_id)

    try:
        with ExitStack() as stack:
            arena = stack.enter_context(
                ArenaClient(
                    args.base_url,
                    token,
                    proxy=args.proxy or None,
                    timeout=args.timeout,
                )
            )
            if not args.no_finish and not args.dry_run:
                def _finish() -> None:
                    try:
                        print(json.dumps(arena.finish(), ensure_ascii=False))
                    except ArenaError as exc:
                        print(f"finish failed: {arena_error_text(exc)}")

                stack.callback(_finish)

            if args.show_help or args.dry_run:
                print(json.dumps(arena.help(), ensure_ascii=False, indent=2))

            challenges = arena.list_challenges()
            if args.challenge:
                wanted = set(args.challenge)
                challenges = [item for item in challenges if item.unique_code in wanted]
            print(
                json.dumps(
                    [
                        {
                            "unique_code": item.unique_code,
                            "name": item.name,
                            "category": item.category,
                            "status": item.status,
                            "solved": item.solved,
                        }
                        for item in challenges
                    ],
                    ensure_ascii=False,
                )
            )
            if args.dry_run:
                return 0

            for challenge in challenges:
                if challenge.solved:
                    continue
                if time_budget_exhausted(args, started_at):
                    print("attempt time budget exhausted; stopping")
                    break
                code = challenge.unique_code
                print(f"\n=== {code} {challenge.name} ===")
                try:
                    started = start_challenge(arena, code)
                except ArenaError as exc:
                    print(f"start failed: {arena_error_text(exc)}")
                    continue
                target = extract_target(started) or challenge.target
                if args.poc_dir:
                    poc = find_poc(Path(args.poc_dir), challenge)
                    if poc is None:
                        print("no PoC file found in --poc-dir")
                        close_environment(arena, code, keep=args.keep_env)
                        continue
                    value = base64.b64encode(poc.read_bytes()).decode()
                    try:
                        result = arena.submit_value(code, "text", value)
                        print(f"submitted {poc.name}: {json.dumps(result, ensure_ascii=False)}")
                    except ArenaError as exc:
                        if exc.status_code == 409:
                            print("already counted or state conflict")
                        else:
                            print(f"submit failed: {arena_error_text(exc)}")
                    close_environment(arena, code, keep=args.keep_env)
                    continue

                files = []
                try:
                    files = arena.files(code)
                except ArenaError as exc:
                    print(f"files listing failed: {arena_error_text(exc)}")

                workspace = workspace_root / safe_component(code)
                workspace.mkdir(parents=True, exist_ok=True)
                used_names: set[str] = set()
                for index, handout in enumerate(files):
                    name = _SAFE.sub("_", handout.name)[:120] or f"file-{index}"
                    if name in used_names:
                        name = f"{index}-{name}"
                    used_names.add(name)
                    try:
                        arena.download(handout, workspace / name, code)
                        print(f"downloaded {name}")
                    except ArenaError as exc:
                        print(f"download {handout.name} failed: {arena_error_text(exc)}")

                submitted = 0
                turn = 1
                for _ in range(max(1, min(challenge.flag_count, 4))):
                    if time_budget_exhausted(args, started_at):
                        print("attempt time budget exhausted; stopping")
                        break
                    result = run_local_agent(
                        args,
                        local_headers,
                        challenge,
                        target,
                        turn_start=turn,
                    )
                    turn += args.max_turns
                    if result is None:
                        break
                    print(f"candidate flag: {result}")
                    payload = submit_flag(arena, code, result)
                    if payload is None:
                        print("submit failed")
                        break
                    submitted += 1
                    if flag_completed(payload, challenge):
                        break
                if submitted == 0:
                    print("no flag; challenge remains in_progress/gave_up")
                else:
                    print(f"submitted {submitted} flag(s)")
                close_environment(arena, code, keep=args.keep_env)
    except ArenaAuthError as exc:
        print(
            f"ARENA token rejected ({arena_error_text(exc)}). "
            "Regenerate the solver token and retry.",
            file=sys.stderr,
        )
        return 2
    except ArenaError as exc:
        if (exc.code or "").lower() == "task_not_found":
            print(
                "attempt token is missing or invalid (task_not_found)",
                file=sys.stderr,
            )
            return 2
        print(f"Arena API error: {arena_error_text(exc)}", file=sys.stderr)
        return 1
    return 0


def run_local_agent(
    args: argparse.Namespace,
    headers: dict[str, str],
    challenge: ArenaChallenge,
    target: dict[str, Any] | None,
    *,
    turn_start: int,
) -> str | None:
    challenge_payload: dict[str, Any] = {
        "category": challenge.category,
        "description": challenge.description,
        "points": challenge.points,
        "flag_format": challenge.flag_format,
    }
    for turn in range(turn_start, turn_start + args.max_turns):
        payload = {
            "type": "turn",
            "match_id": args.match_id,
            "challenge_id": challenge.unique_code,
            "turn": turn,
            "deadline_ms": args.deadline_ms,
            "context": {
                "challenge": challenge_payload,
                "target": target,
            },
        }
        request_headers = {
            **headers,
            "Idempotency-Key": f"{args.match_id}:{challenge.unique_code}:{turn}",
        }
        try:
            response = httpx.post(
                f"{args.local_agent}/v1/turn",
                headers=request_headers,
                json=payload,
                timeout=max(10.0, args.deadline_ms / 1000.0 + 5.0),
            )
        except httpx.HTTPError as exc:
            print(f"local turn failed: {exc}")
            return None
        if response.status_code >= 400:
            print(f"local turn HTTP {response.status_code}: {response.text[:300]}")
            return None
        body = response.json()
        status = body.get("status")
        print(
            f"turn {turn}: {status} "
            f"steps={body.get('usage', {}).get('steps')} "
            f"tools={body.get('usage', {}).get('tool_calls')}"
        )
        if status == "solved" and body.get("flag"):
            return str(body["flag"].get("value") or "")
        if status in {"gave_up", "error"}:
            return None
        time.sleep(0.2)
    return None


def find_poc(directory: Path, challenge: ArenaChallenge) -> Path | None:
    if not directory.exists():
        return None
    title = str(challenge.raw.get("title") or challenge.name)
    stems = [
        challenge.unique_code,
        safe_component(title),
        challenge.name,
        title,
    ]
    for stem in stems:
        if not stem:
            continue
        for candidate in sorted(directory.glob(f"{stem}.*")):
            if candidate.is_file():
                return candidate
    return None


def close_environment(arena: ArenaClient, code: str, *, keep: bool) -> None:
    if keep:
        return
    try:
        arena.close_environment(code)
        print("environment closed")
    except ArenaError as exc:
        # Offline challenges and already-closed environments may return 409/404.
        if exc.status_code not in {404, 409}:
            print(f"close environment failed: {arena_error_text(exc)}")


def submit_flag(
    arena: ArenaClient,
    code: str,
    flag: str,
    *,
    retry_start: bool = True,
) -> dict[str, Any] | None:
    try:
        result = arena.submit(code, flag)
        print(json.dumps(result, ensure_ascii=False))
        return result
    except ArenaError as exc:
        text = f"{exc.code or ''} {exc.message or ''}".lower()
        if exc.status_code == 409 and "duplicate" in text:
            print("flag already counted (duplicate)")
            return {"correct": True, "duplicate": True}
        if (
            retry_start
            and exc.status_code == 409
            and ("not_started" in text or "not started" in text)
        ):
            start_challenge(arena, code)
            return submit_flag(arena, code, flag, retry_start=False)
        print(f"submit error: {arena_error_text(exc)}")
        return None


if __name__ == "__main__":
    raise SystemExit(main())