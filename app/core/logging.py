from __future__ import annotations

import json
import logging
import logging.handlers
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_FILE_LOCK = threading.Lock()

_SENSITIVE_KEY = re.compile(
    r"(api[_-]?key|authorization|secret|token|password|passwd|credential|flag)",
    re.IGNORECASE,
)
_FLAG_VALUE = re.compile(r"[A-Za-z0-9_]+\{[^{}\s]{1,200}\}")


def redact(value: Any, key: str | None = None) -> Any:
    """Recursively redact secrets and flags from log payloads."""
    if key is not None and _SENSITIVE_KEY.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _FLAG_VALUE.sub("[REDACTED_FLAG]", value)
    return value


class _JsonlRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating JSONL handler with a process-wide lock.

    Several component loggers share one file; without a shared lock their
    handlers could interleave a line under concurrent requests.
    """

    def emit(self, record: logging.LogRecord) -> None:
        with _FILE_LOCK:
            super().emit(record)


def get_logger(
    name: str,
    level: str = "INFO",
    *,
    log_file: Path | str | None = None,
    log_max_bytes: int = 10 * 1024 * 1024,
    log_backup_count: int = 5,
) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    if log_file is not None:
        target = Path(log_file)
        target.parent.mkdir(parents=True, exist_ok=True)
        target_str = str(target.resolve())
        has_file_handler = False
        for handler in list(logger.handlers):
            if not isinstance(handler, logging.FileHandler):
                continue
            if getattr(handler, "baseFilename", None) == target_str:
                has_file_handler = True
                continue
            # Reconfigure to a new log file (mostly useful in tests).
            logger.removeHandler(handler)
            handler.close()
        if not has_file_handler:
            file_handler = _JsonlRotatingFileHandler(
                target_str,
                maxBytes=max(1024, int(log_max_bytes)),
                backupCount=max(0, int(log_backup_count)),
                encoding="utf-8",
            )
            file_handler.setFormatter(logging.Formatter("%(message)s"))
            logger.addHandler(file_handler)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    return logger


def log_event(logger: logging.Logger, event: str, level: str = "info", **fields: Any) -> None:
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "level": level.upper(),
        "event": event,
        **redact(fields),
    }
    line = json.dumps(payload, ensure_ascii=False, default=str)
    getattr(logger, level.lower(), logger.info)(line)