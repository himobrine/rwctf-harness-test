from __future__ import annotations

import json
import os
import shutil
import signal
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class ProcessHandle:
    pid: int
    pgid: int
    match_id: str
    challenge_id: str
    started_at: float


class ProcessTracker:
    """Tracks tool subprocess groups so a challenge can be cleaned up.

    ``start_new_session=True`` in the tool runner puts each tool and its
    children into a dedicated process group.  Cleanup signals the group,
    never an unrelated process.
    """

    def __init__(self, persist_path: Path | str | None = None) -> None:
        self._lock = threading.RLock()
        self._persist_path = Path(persist_path) if persist_path else None
        self._handles: dict[int, ProcessHandle] = {}
        self._load()

    def _load(self) -> None:
        if self._persist_path is None or not self._persist_path.exists():
            return
        try:
            raw = json.loads(self._persist_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, list):
            return
        with self._lock:
            for item in raw:
                try:
                    handle = ProcessHandle(
                        pid=int(item["pid"]),
                        pgid=int(item["pgid"]),
                        match_id=str(item["match_id"]),
                        challenge_id=str(item["challenge_id"]),
                        started_at=float(item.get("started_at") or time.time()),
                    )
                except (KeyError, TypeError, ValueError):
                    continue
                self._handles[handle.pid] = handle

    def _save(self) -> None:
        if self._persist_path is None:
            return
        with self._lock:
            payload = json.dumps(
                [asdict(handle) for handle in self._handles.values()],
                ensure_ascii=False,
            )
            try:
                self._persist_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self._persist_path.with_suffix(
                    self._persist_path.suffix + ".tmp"
                )
                temporary.write_text(payload, encoding="utf-8")
                temporary.replace(self._persist_path)
            except OSError:
                return

    def register(self, pid: int, match_id: str, challenge_id: str) -> None:
        try:
            pgid = os.getpgid(pid)
        except (ProcessLookupError, PermissionError):
            pgid = pid
        with self._lock:
            self._handles[pid] = ProcessHandle(
                pid=pid,
                pgid=pgid,
                match_id=match_id,
                challenge_id=challenge_id,
                started_at=time.time(),
            )
            self._save()

    def unregister(self, pid: int) -> None:
        with self._lock:
            self._handles.pop(pid, None)
            self._save()

    def list_for(self, match_id: str, challenge_id: str) -> list[ProcessHandle]:
        with self._lock:
            return [
                handle
                for handle in self._handles.values()
                if handle.match_id == match_id and handle.challenge_id == challenge_id
            ]

    def cleanup(self, match_id: str, challenge_id: str) -> int:
        handles = self.list_for(match_id, challenge_id)
        for handle in handles:
            self._signal_group(handle.pgid, signal.SIGTERM)
        for handle in handles:
            self._signal_group(handle.pgid, signal.SIGKILL)
        with self._lock:
            for handle in handles:
                self._handles.pop(handle.pid, None)
            self._save()
        return len(handles)

    def cleanup_all(self) -> int:
        with self._lock:
            handles = list(self._handles.values())
        for handle in handles:
            self._signal_group(handle.pgid, signal.SIGKILL)
        with self._lock:
            self._handles.clear()
            self._save()
        return len(handles)

    def cleanup_stale(self) -> int:
        """Kill process groups persisted by a previous process."""
        return self.cleanup_all()

    @staticmethod
    def _signal_group(pgid: int, sig: signal.Signals) -> None:
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            return


class CleanupService:
    """Per-challenge cleanup for processes and temporary files."""

    def __init__(
        self,
        tracker: ProcessTracker,
        workspace_root: Path | str,
        *,
        logger=None,
    ):
        self.tracker = tracker
        self.workspace_root = Path(workspace_root)
        self.logger = logger

    def cleanup_challenge(
        self,
        match_id: str,
        challenge_id: str,
        workspace: Path | None = None,
    ) -> dict[str, int]:
        killed = self.tracker.cleanup(match_id, challenge_id)
        removed = self._remove_temp(workspace) if workspace is not None else 0
        if self.logger is not None:
            from app.core.logging import log_event

            log_event(
                self.logger,
                "cleanup",
                match_id=match_id,
                challenge_id=challenge_id,
                killed_processes=killed,
                removed_temp=removed,
            )
        return {"killed_processes": killed, "removed_temp": removed}

    def cleanup_all(self) -> int:
        return self.tracker.cleanup_all()

    def cleanup_stale_processes(self) -> int:
        killed = self.tracker.cleanup_stale()
        if self.logger is not None and killed:
            from app.core.logging import log_event

            log_event(
                self.logger,
                "cleanup_stale_processes",
                level="warning",
                killed_processes=killed,
            )
        return killed

    def cleanup_stale_temp(self) -> int:
        return self._remove_temp(self.workspace_root)

    @staticmethod
    def _remove_temp(root: Path) -> int:
        if root is None or not root.exists():
            return 0
        removed = 0
        for path in root.rglob(".agent_tmp*"):
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
        return removed