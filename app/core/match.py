from __future__ import annotations

import time
from dataclasses import dataclass

from app.storage.db import Database


@dataclass
class MatchClock:
    match_id: str
    started_at: float
    budget_ms: int

    def elapsed_ms(self, now: float | None = None) -> int:
        current = time.time() if now is None else now
        return max(0, int((current - self.started_at) * 1000))

    def remaining_ms(self, now: float | None = None) -> int:
        return max(0, self.budget_ms - self.elapsed_ms(now))

    def reserve_reached(self, reserve_ms: int, now: float | None = None) -> bool:
        return self.remaining_ms(now) <= max(0, reserve_ms)


class MatchStore:
    """Persistent match clock.

    The first turn for a match starts the clock.  A process restart keeps the
    original start time, so a 5-hour match budget cannot be reset by a crash.
    """

    def __init__(self, db: Database):
        self.db = db

    def get_or_create(self, match_id: str, budget_ms: int) -> MatchClock:
        now = time.time()
        self.db.execute(
            """
            INSERT INTO matches (match_id, started_at, budget_ms, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(match_id) DO NOTHING
            """,
            (match_id, now, max(1, int(budget_ms)), now),
        )
        row = self.db.query_one(
            "SELECT match_id, started_at, budget_ms FROM matches WHERE match_id = ?",
            (match_id,),
        )
        if row is None:
            # Should not happen, but keep the endpoint alive.
            return MatchClock(match_id=match_id, started_at=now, budget_ms=budget_ms)
        self.db.execute(
            "UPDATE matches SET updated_at = ? WHERE match_id = ?",
            (now, match_id),
        )
        return MatchClock(
            match_id=str(row["match_id"]),
            started_at=float(row["started_at"]),
            budget_ms=int(row["budget_ms"]),
        )

    def get(self, match_id: str) -> MatchClock | None:
        row = self.db.query_one(
            "SELECT match_id, started_at, budget_ms FROM matches WHERE match_id = ?",
            (match_id,),
        )
        if row is None:
            return None
        return MatchClock(
            match_id=str(row["match_id"]),
            started_at=float(row["started_at"]),
            budget_ms=int(row["budget_ms"]),
        )