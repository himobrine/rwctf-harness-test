from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from typing import Any

from app.core.errors import Conflict
from app.storage.db import Database


@dataclass
class IdempotencyRecord:
    key: str
    request_hash: str
    status: str
    response: dict[str, Any] | None
    error: dict[str, Any] | None
    retryable: bool
    side_effect_intent: dict[str, Any] | None
    side_effect_done: dict[str, Any] | None
    created_at: float
    updated_at: float
    expires_at: float

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "IdempotencyRecord":
        def _json(value: str | None) -> Any:
            if not value:
                return None
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return None

        return cls(
            key=row["key"],
            request_hash=row["request_hash"],
            status=row["status"],
            response=_json(row.get("response_json")),
            error=_json(row.get("error_json")),
            retryable=bool(row.get("retryable")),
            side_effect_intent=_json(row.get("side_effect_intent_json")),
            side_effect_done=_json(row.get("side_effect_done_json")),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            expires_at=float(row["expires_at"]),
        )


@dataclass
class BeginResult:
    status: str  # new | cached | in_flight | terminal
    record: IdempotencyRecord | None


class IdempotencyStore:
    """Durable idempotency with in-process in-flight coordination.

    M1 is single-instance.  A multi-instance deployment needs a shared
    lock/lease (e.g. Redis) instead of the in-process event map.
    """

    def __init__(
        self,
        db: Database,
        ttl_seconds: int = 86_400,
        *,
        stale_after_seconds: int = 60,
    ):
        self.db = db
        self.ttl_seconds = ttl_seconds
        self.stale_after_seconds = stale_after_seconds
        self._lock = threading.RLock()
        self._events: dict[str, threading.Event] = {}
        self._calls = 0
        self.mark_stale_in_flight()

    def _get(self, key: str) -> IdempotencyRecord | None:
        row = self.db.query_one("SELECT * FROM idempotency WHERE key = ?", (key,))
        if row is None:
            return None
        record = IdempotencyRecord.from_row(row)
        if record.expires_at < time.time():
            self.db.execute("DELETE FROM idempotency WHERE key = ?", (key,))
            self._events.pop(key, None)
            return None
        return record

    def _insert_in_flight(self, key: str, request_hash: str) -> None:
        now = time.time()
        self.db.execute(
            """
            INSERT INTO idempotency (
                key, request_hash, status, response_json, error_json,
                retryable, side_effect_intent_json, side_effect_done_json,
                created_at, updated_at, expires_at
            ) VALUES (?, ?, 'in_flight', NULL, NULL, 0, NULL, NULL, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                request_hash = excluded.request_hash,
                status = 'in_flight',
                response_json = NULL,
                error_json = NULL,
                retryable = 0,
                updated_at = excluded.updated_at,
                expires_at = excluded.expires_at
            """,
            (key, request_hash, now, now, now + self.ttl_seconds),
        )

    def begin(self, key: str, request_hash: str) -> BeginResult:
        with self._lock:
            self._calls += 1
            if self._calls % 100 == 0:
                self.cleanup_expired()
            record = self._get(key)
            if record is not None:
                if record.request_hash != request_hash:
                    raise Conflict("idempotency key reused with a different request body")
                if record.status == "completed":
                    return BeginResult("cached", record)
                if record.status == "failed_terminal":
                    return BeginResult("terminal", record)
                if record.status == "in_flight":
                    if key in self._events:
                        return BeginResult("in_flight", record)
                    # Leftover from a previous process: take it over.
                    self._insert_in_flight(key, request_hash)
                    self._events[key] = threading.Event()
                    return BeginResult("new", self._get(key))
                if record.status == "failed_retryable":
                    self._insert_in_flight(key, request_hash)
                    self._events[key] = threading.Event()
                    return BeginResult("new", self._get(key))
                # Unknown status: treat as retryable.
                self._insert_in_flight(key, request_hash)
                self._events[key] = threading.Event()
                return BeginResult("new", self._get(key))

            self._insert_in_flight(key, request_hash)
            self._events[key] = threading.Event()
            return BeginResult("new", self._get(key))

    def wait(self, key: str, timeout_seconds: float) -> IdempotencyRecord | None:
        with self._lock:
            event = self._events.get(key)
        if event is not None:
            event.wait(max(0.0, timeout_seconds))
        return self._get(key)

    def complete(self, key: str, response: dict[str, Any]) -> None:
        now = time.time()
        with self._lock:
            self.db.execute(
                """
                UPDATE idempotency
                SET status = 'completed',
                    response_json = ?,
                    error_json = NULL,
                    retryable = 0,
                    updated_at = ?,
                    expires_at = ?
                WHERE key = ?
                """,
                (
                    json.dumps(response, ensure_ascii=False),
                    now,
                    now + self.ttl_seconds,
                    key,
                ),
            )
            event = self._events.pop(key, None)
            if event is not None:
                event.set()

    def fail(
        self,
        key: str,
        error: dict[str, Any],
        *,
        retryable: bool,
    ) -> None:
        now = time.time()
        status = "failed_retryable" if retryable else "failed_terminal"
        with self._lock:
            self.db.execute(
                """
                UPDATE idempotency
                SET status = ?,
                    response_json = NULL,
                    error_json = ?,
                    retryable = ?,
                    updated_at = ?,
                    expires_at = ?
                WHERE key = ?
                """,
                (
                    status,
                    json.dumps(error, ensure_ascii=False),
                    1 if retryable else 0,
                    now,
                    now + self.ttl_seconds,
                    key,
                ),
            )
            event = self._events.pop(key, None)
            if event is not None:
                event.set()

    def record_side_effect(
        self,
        key: str,
        kind: str,
        payload: dict[str, Any],
        *,
        done: bool,
    ) -> None:
        with self._lock:
            record = self._get(key)
            if record is None:
                return
            target = dict(record.side_effect_done or {}) if done else dict(record.side_effect_intent or {})
            entries = list(target.get(kind) or [])
            entries.append({"at": time.time(), "payload": payload})
            target[kind] = entries[-20:]
            column = "side_effect_done_json" if done else "side_effect_intent_json"
            self.db.execute(
                f"UPDATE idempotency SET {column} = ?, updated_at = ? WHERE key = ?",
                (json.dumps(target, ensure_ascii=False), time.time(), key),
            )

    def mark_stale_in_flight(self) -> None:
        cutoff = time.time() - self.stale_after_seconds
        rows = self.db.query_all(
            """
            SELECT key, side_effect_intent_json, side_effect_done_json
            FROM idempotency
            WHERE status = 'in_flight' AND updated_at < ?
            """,
            (cutoff,),
        )
        now = time.time()
        for row in rows:
            has_intent = bool(row.get("side_effect_intent_json"))
            if has_intent:
                # We may have performed an external side effect.  Retrying
                # could double-submit a flag, so fail closed.
                status = "failed_terminal"
                retryable = 0
                error = {
                    "type": "error",
                    "code": "SIDE_EFFECT_UNKNOWN",
                    "message": "request was interrupted after a side effect; not retried",
                    "retryable": False,
                    "status_code": 409,
                }
            else:
                status = "failed_retryable"
                retryable = 1
                error = {
                    "type": "error",
                    "code": "STALE_IN_FLIGHT",
                    "message": "request was interrupted before completion",
                    "retryable": True,
                    "status_code": 503,
                }
            self.db.execute(
                """
                UPDATE idempotency
                SET status = ?,
                    retryable = ?,
                    error_json = ?,
                    updated_at = ?
                WHERE key = ?
                """,
                (
                    status,
                    retryable,
                    json.dumps(error, ensure_ascii=False),
                    now,
                    row["key"],
                ),
            )

    def cleanup_expired(self) -> int:
        now = time.time()
        with self._lock:
            rows = self.db.query_all(
                "SELECT key FROM idempotency WHERE expires_at < ?",
                (now,),
            )
            for row in rows:
                self._events.pop(row["key"], None)
            cur = self.db.execute("DELETE FROM idempotency WHERE expires_at < ?", (now,))
            return int(cur.rowcount or 0)