from __future__ import annotations

import time

from app.storage.db import Database


class QueueStore:
    """Minimal global challenge queue backed by SQLite."""

    def __init__(self, db: Database):
        self.db = db

    def upsert(
        self,
        match_id: str,
        challenge_id: str,
        *,
        priority: float = 0.0,
        status: str = "queued",
    ) -> None:
        self.db.execute(
            """
            INSERT INTO queue (match_id, challenge_id, priority, status, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(match_id, challenge_id) DO UPDATE SET
                priority = excluded.priority,
                status = excluded.status,
                updated_at = excluded.updated_at
            """,
            (match_id, challenge_id, float(priority), status, time.time()),
        )

    def set_status(self, match_id: str, challenge_id: str, status: str) -> None:
        self.db.execute(
            """
            UPDATE queue
            SET status = ?, updated_at = ?
            WHERE match_id = ? AND challenge_id = ?
            """,
            (status, time.time(), match_id, challenge_id),
        )

    def list(self, match_id: str) -> list[dict]:
        return self.db.query_all(
            """
            SELECT match_id, challenge_id, priority, status, updated_at
            FROM queue
            WHERE match_id = ?
            ORDER BY priority DESC, updated_at ASC
            """,
            (match_id,),
        )

    def choose(self, match_id: str) -> str | None:
        row = self.db.query_one(
            """
            SELECT challenge_id
            FROM queue
            WHERE match_id = ? AND status IN ('queued', 'paused', 'active', 'in_progress')
            ORDER BY priority DESC, updated_at ASC
            LIMIT 1
            """,
            (match_id,),
        )
        return str(row["challenge_id"]) if row else None