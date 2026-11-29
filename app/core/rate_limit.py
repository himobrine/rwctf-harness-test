from __future__ import annotations

import threading
import time


class RateLimiter:
    """Small in-process token bucket.

    M1 is single-instance.  A multi-instance deployment should use a shared
    limiter (Redis/edge proxy), otherwise each instance has its own bucket.
    """

    def __init__(self, per_minute: int, burst: int = 0):
        self.per_minute = max(0, int(per_minute))
        self.rate_per_second = self.per_minute / 60.0 if self.per_minute else 0.0
        self.burst = max(1, int(burst or self.per_minute or 1))
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str, *, now: float | None = None) -> bool:
        if self.per_minute <= 0:
            return True
        current = time.monotonic() if now is None else now
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), current))
            tokens = min(float(self.burst), tokens + (current - last) * self.rate_per_second)
            if tokens < 1.0:
                self._buckets[key] = (tokens, current)
                return False
            self._buckets[key] = (tokens - 1.0, current)
            if len(self._buckets) > 2000:
                cutoff = current - 300
                self._buckets = {
                    bucket_key: value
                    for bucket_key, value in self._buckets.items()
                    if value[1] >= cutoff
                }
            return True

    def retry_after_seconds(self) -> int:
        if self.rate_per_second <= 0:
            return 0
        return max(1, int(1.0 / self.rate_per_second + 0.999))