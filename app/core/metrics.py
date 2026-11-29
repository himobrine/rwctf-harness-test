from __future__ import annotations

import math
import re
import threading
from collections import deque
from typing import Any

_norm = re.compile(r"[^A-Za-z0-9_]")


def _metric_name(name: str) -> str:
    cleaned = _norm.sub("_", name.strip())
    if not cleaned:
        return "agent_unknown"
    if not cleaned.startswith("agent_"):
        cleaned = f"agent_{cleaned}"
    return cleaned


def _label_value(value: Any) -> str:
    text = str(value)
    return (
        text.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )


def _labels(labels: dict[str, Any]) -> str:
    if not labels:
        return ""
    body = ",".join(
        f'{_norm.sub("_", str(key))}="{_label_value(value)}"'
        for key, value in sorted(labels.items())
    )
    return "{" + body + "}"


class Metrics:
    """Tiny dependency-free Prometheus text exporter."""

    def __init__(self, latency_window: int = 2000):
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._latencies: dict[
            tuple[str, tuple[tuple[str, str], ...]],
            deque[float],
        ] = {}
        self._latency_window = latency_window

    @staticmethod
    def _key(labels: dict[str, Any]) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((str(key), str(value)) for key, value in labels.items()))

    def inc(self, name: str, value: float = 1.0, **labels: Any) -> None:
        key = (_metric_name(name), self._key(labels))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0.0) + float(value)

    def observe(self, name: str, value_ms: float, **labels: Any) -> None:
        key = (_metric_name(name), self._key(labels))
        with self._lock:
            bucket = self._latencies.get(key)
            if bucket is None:
                bucket = deque(maxlen=self._latency_window)
                self._latencies[key] = bucket
            bucket.append(float(value_ms))

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            counters = {
                f"{name}{_labels(dict(labels))}": value
                for (name, labels), value in self._counters.items()
            }
        return counters

    def render_prometheus(self) -> str:
        with self._lock:
            counters = list(self._counters.items())
            latencies = {
                key: list(bucket)
                for key, bucket in self._latencies.items()
            }

        lines: list[str] = []
        counter_groups: dict[str, list[tuple[tuple[tuple[str, str], ...], float]]] = {}
        for (name, labels), value in counters:
            counter_groups.setdefault(name, []).append((labels, value))
        for name, rows in sorted(counter_groups.items()):
            metric = name if name.endswith("_total") else f"{name}_total"
            lines.append(f"# TYPE {metric} counter")
            for labels, value in rows:
                lines.append(f"{metric}{_labels(dict(labels))} {value}")

        latency_groups: dict[str, list[tuple[tuple[tuple[str, str], ...], list[float]]]] = {}
        for (name, labels), values in latencies.items():
            latency_groups.setdefault(name, []).append((labels, values))
        for name, rows in sorted(latency_groups.items()):
            metric = name if name.endswith("_ms") else f"{name}_ms"
            lines.append(f"# TYPE {metric} gauge")
            for labels, values in rows:
                if not values:
                    continue
                ordered = sorted(values)
                label_dict = dict(labels)
                for quantile in (0.5, 0.95, 0.99):
                    index = max(
                        0,
                        min(
                            len(ordered) - 1,
                            math.ceil(quantile * len(ordered)) - 1,
                        ),
                    )
                    quantile_labels = dict(label_dict)
                    quantile_labels["quantile"] = str(quantile)
                    lines.append(
                        f"{metric}{_labels(quantile_labels)} {ordered[index]:.3f}"
                    )
                lines.append(
                    f"{metric}_count{_labels(label_dict)} {len(ordered)}"
                )
                lines.append(
                    f"{metric}_sum{_labels(label_dict)} {sum(ordered):.3f}"
                )
        return "\n".join(lines) + ("\n" if lines else "")