from __future__ import annotations

import json
import logging
import threading
import time

from app.core.logging import log_event
from app.core.state import AgentState
from app.storage.db import Database


class MemoryStore:
    """Durable per-challenge memory.

    M1 uses SQLite.  The schema is intentionally small: a JSON document per
    (match_id, challenge_id).  Raw tool output is stored separately and
    referenced by evidence_ref.
    """

    def __init__(self, db: Database, *, logger: logging.Logger | None = None):
        self.db = db
        self.logger = logger
        self._locks_guard = threading.Lock()
        self._locks: dict[tuple[str, str], threading.RLock] = {}

    def lock(self, match_id: str, challenge_id: str) -> threading.RLock:
        """Serialize read-modify-write turns for one challenge."""
        key = (match_id, challenge_id)
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._locks[key] = lock
            return lock

    def get(self, match_id: str, challenge_id: str) -> AgentState | None:
        row = self.db.query_one(
            "SELECT data_json FROM memory WHERE match_id = ? AND challenge_id = ?",
            (match_id, challenge_id),
        )
        if row is None:
            return None
        try:
            data = json.loads(row["data_json"])
        except json.JSONDecodeError:
            return None
        state = AgentState.from_dict(data)
        state.match_id = match_id
        state.challenge_id = challenge_id
        return state

    def get_or_create(self, match_id: str, challenge_id: str) -> AgentState:
        state = self.get(match_id, challenge_id)
        if state is not None:
            return state
        state = AgentState(match_id=match_id, challenge_id=challenge_id)
        self.save(state)
        return state

    def save(self, state: AgentState) -> None:
        state.touch()
        payload = json.dumps(state.to_dict(), ensure_ascii=False)
        self.db.execute(
            """
            INSERT INTO memory (match_id, challenge_id, data_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(match_id, challenge_id) DO UPDATE SET
                data_json = excluded.data_json,
                updated_at = excluded.updated_at
            """,
            (state.match_id, state.challenge_id, payload, time.time()),
        )
        if self.logger is not None:
            log_event(
                self.logger,
                "memory_write",
                match_id=state.match_id,
                challenge_id=state.challenge_id,
                status=state.status,
                facts=len(state.confirmed_facts),
                failures=len(state.failed_directions),
                steps=state.steps_used,
            )

    def delete(self, match_id: str, challenge_id: str) -> None:
        self.db.execute(
            "DELETE FROM memory WHERE match_id = ? AND challenge_id = ?",
            (match_id, challenge_id),
        )

    def list_for_match(self, match_id: str) -> list[AgentState]:
        rows = self.db.query_all(
            "SELECT data_json FROM memory WHERE match_id = ? ORDER BY updated_at DESC",
            (match_id,),
        )
        states: list[AgentState] = []
        for row in rows:
            try:
                states.append(AgentState.from_dict(json.loads(row["data_json"])))
            except json.JSONDecodeError:
                continue
        return states