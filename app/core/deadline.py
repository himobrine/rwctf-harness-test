from __future__ import annotations

import time


class DeadlineBudget:
    """Monotonic per-turn budget.

    The endpoint keeps a reserve for serialization, network and the final
    write.  Tools and model calls must finish inside ``work`` budget.
    """

    def __init__(
        self,
        deadline_ms: int,
        *,
        reserve_ratio: float = 0.15,
        min_reserve_ms: int = 300,
    ):
        self.deadline_ms = max(1, int(deadline_ms))
        self.started = time.monotonic()
        self.reserve_ms = max(min_reserve_ms, int(self.deadline_ms * reserve_ratio))
        self.work_ms = max(1, self.deadline_ms - self.reserve_ms)

    @property
    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    @property
    def remaining_work_ms(self) -> int:
        return max(0, self.work_ms - self.elapsed_ms)

    @property
    def remaining_total_ms(self) -> int:
        return max(0, self.deadline_ms - self.elapsed_ms)

    def can_start_step(self, min_step_ms: int) -> bool:
        return self.remaining_work_ms >= max(1, min_step_ms)

    def tool_timeout_ms(self, requested_ms: int) -> int:
        # Never let a tool run past the turn's work budget.
        return max(1, min(int(requested_ms), self.remaining_work_ms))