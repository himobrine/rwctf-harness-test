from __future__ import annotations

import time

import pytest

from app.config import Settings
from app.core.errors import AuthError
from app.core.logging import get_logger, log_event, redact
from app.core.security import hmac_signature, verify_auth


def test_redaction_hides_secrets_and_flags() -> None:
    payload = {
        "api_key": "sk-live",
        "flag": "flag{secret}",
        "nested": {"token": "abc", "safe": "ok"},
    }
    cleaned = redact(payload)
    assert cleaned["api_key"] == "[REDACTED]"
    assert cleaned["flag"] == "[REDACTED]"
    assert cleaned["nested"]["token"] == "[REDACTED]"
    assert cleaned["nested"]["safe"] == "ok"

    reason = redact({"reason": "found flag{leaked_in_reason}"})
    assert "flag{leaked_in_reason}" not in reason["reason"]


def test_jsonl_log_file_redacts(tmp_path) -> None:
    log_file = tmp_path / "logs" / "agent.jsonl"
    logger = get_logger("test.jsonl", log_file=log_file)
    log_event(logger, "flag_submit", flag="flag{secret}", reason="saw flag{secret}")
    content = log_file.read_text(encoding="utf-8")
    assert "flag{secret}" not in content
    assert "[REDACTED" in content


def test_jsonl_log_rotates(tmp_path) -> None:
    log_file = tmp_path / "logs" / "agent.jsonl"
    logger = get_logger(
        "test.rotate",
        log_file=log_file,
        log_max_bytes=512,
        log_backup_count=1,
    )
    for index in range(100):
        log_event(logger, "rotate", value=index)
    assert log_file.exists()
    assert any(path.name.endswith(".1") for path in log_file.parent.iterdir())


def test_bearer_auth() -> None:
    settings = Settings(auth_mode="bearer", platform_secret="s3cr3t")
    verify_auth({"Authorization": "Bearer s3cr3t"}, b"{}", settings)
    with pytest.raises(AuthError):
        verify_auth({"Authorization": "Bearer wrong"}, b"{}", settings)


def test_hmac_auth() -> None:
    settings = Settings(auth_mode="hmac", platform_secret="s3cr3t")
    timestamp = str(int(time.time()))
    body = b'{"type":"turn"}'
    signature = hmac_signature("s3cr3t", timestamp, body)
    verify_auth(
        {
            "X-Platform-Timestamp": timestamp,
            "X-Platform-Signature": signature,
        },
        body,
        settings,
    )
    with pytest.raises(AuthError):
        verify_auth(
            {
                "X-Platform-Timestamp": timestamp,
                "X-Platform-Signature": "bad",
            },
            body,
            settings,
        )