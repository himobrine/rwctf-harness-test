from __future__ import annotations

import hashlib
import re
import threading
import time
from pathlib import Path

from app.core.errors import BadRequest
from app.storage.db import Database

_SAFE_COMPONENT = re.compile(r"[^A-Za-z0-9_.-]")
_MAX_READ_BYTES = 1_048_576


class EvidenceStore:
    """Raw evidence files with bounded, path-safe reads."""

    def __init__(self, data_dir: Path | str, db: Database | None = None):
        self.data_dir = Path(data_dir)
        self.evidence_root = (self.data_dir / "evidence").resolve()
        self.evidence_root.mkdir(parents=True, exist_ok=True)
        self.db = db
        self._lock = threading.Lock()
        self._last_cleanup = 0.0

    @staticmethod
    def _safe_component(value: str) -> str:
        cleaned = _SAFE_COMPONENT.sub("_", value)[:120]
        return cleaned or "unknown"

    def save(
        self,
        match_id: str,
        challenge_id: str,
        data: bytes | str,
        *,
        suffix: str = ".txt",
    ) -> str:
        if isinstance(data, str):
            raw = data.encode("utf-8", errors="replace")
        else:
            raw = bytes(data)
        suffix = suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix) else ".txt"
        digest = hashlib.sha256(raw).hexdigest()
        rel_dir = Path("evidence") / self._safe_component(match_id) / self._safe_component(challenge_id)
        abs_dir = (self.data_dir / rel_dir).resolve()
        abs_dir.mkdir(parents=True, exist_ok=True)
        abs_path = abs_dir / f"{digest}{suffix}"
        if not abs_path.exists():
            abs_path.write_bytes(raw)
        ref = (rel_dir / f"{digest}{suffix}").as_posix()

        if self.db is not None:
            self.db.execute(
                """
                INSERT INTO evidence (ref, match_id, challenge_id, sha256, path, bytes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ref) DO NOTHING
                """,
                (
                    ref,
                    match_id,
                    challenge_id,
                    digest,
                    str(abs_path),
                    len(raw),
                    time.time(),
                ),
            )
        return ref

    def _resolve(self, ref: str) -> Path:
        if not ref or "\x00" in ref:
            raise BadRequest("invalid evidence reference")
        candidate = (self.data_dir / ref).resolve()
        if not candidate.is_relative_to(self.evidence_root):
            raise BadRequest("evidence reference escapes the evidence root")
        if not candidate.is_file():
            raise BadRequest("evidence reference does not exist")
        return candidate

    def read(self, ref: str, offset: int = 0, limit: int = 65536) -> bytes:
        path = self._resolve(ref)
        offset = max(0, int(offset))
        limit = max(1, min(int(limit), _MAX_READ_BYTES))
        with path.open("rb") as handle:
            handle.seek(offset)
            return handle.read(limit)

    def read_text(self, ref: str, offset: int = 0, limit: int = 65536) -> str:
        return self.read(ref, offset, limit).decode("utf-8", errors="replace")

    def metadata(self, ref: str) -> dict:
        path = self._resolve(ref)
        stat = path.stat()
        return {
            "ref": ref,
            "path": str(path),
            "bytes": stat.st_size,
            "mtime": stat.st_mtime,
        }

    def cleanup(
        self,
        ttl_seconds: int,
        max_bytes: int,
        *,
        min_age_seconds: int = 3600,
    ) -> dict[str, int]:
        """Delete expired evidence and enforce a disk budget.

        Files newer than ``min_age_seconds`` are protected so a cleanup never
        deletes evidence from the in-flight match.  The oldest files are
        removed first when the budget is exceeded.
        """
        now = time.time()
        deleted = 0
        freed = 0
        keep: list[tuple[float, int, Path]] = []
        with self._lock:
            for path in self.evidence_root.rglob("*"):
                if not path.is_file():
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                age = now - stat.st_mtime
                if age > ttl_seconds and age > min_age_seconds:
                    if self._delete(path):
                        deleted += 1
                        freed += stat.st_size
                    continue
                keep.append((stat.st_mtime, stat.st_size, path))

            total = sum(size for _, size, _ in keep)
            if total > max_bytes:
                for mtime, size, path in sorted(keep):
                    if total <= max_bytes:
                        break
                    if now - mtime < min_age_seconds:
                        continue
                    if self._delete(path):
                        total -= size
                        deleted += 1
                        freed += size

            self._remove_empty_dirs()
        return {"deleted": deleted, "freed_bytes": freed}

    def cleanup_if_due(
        self,
        ttl_seconds: int,
        max_bytes: int,
        *,
        interval_seconds: int = 300,
        min_age_seconds: int = 3600,
    ) -> dict[str, int]:
        now = time.time()
        with self._lock:
            if now - self._last_cleanup < interval_seconds:
                return {"deleted": 0, "freed_bytes": 0}
            self._last_cleanup = now
        return self.cleanup(
            ttl_seconds,
            max_bytes,
            min_age_seconds=min_age_seconds,
        )

    def _delete(self, path: Path) -> bool:
        try:
            ref = path.relative_to(self.data_dir).as_posix()
            path.unlink()
        except (OSError, ValueError):
            return False
        if self.db is not None:
            self.db.execute("DELETE FROM evidence WHERE ref = ?", (ref,))
        return True

    def _remove_empty_dirs(self) -> None:
        directories = [
            path
            for path in self.evidence_root.rglob("*")
            if path.is_dir()
        ]
        for directory in sorted(directories, reverse=True):
            try:
                directory.rmdir()
            except OSError:
                continue