from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings


def test_secret_files_are_loaded(monkeypatch, tmp_path: Path) -> None:
    platform_file = tmp_path / "platform.secret"
    model_file = tmp_path / "model.secret"
    platform_file.write_text("platform-secret\n", encoding="utf-8")
    model_file.write_text("model-key\n", encoding="utf-8")
    monkeypatch.setenv("AUTH_MODE", "bearer")
    monkeypatch.setenv("PLATFORM_SHARED_SECRET_FILE", str(platform_file))
    monkeypatch.setenv("MODEL_API_KEY_FILE", str(model_file))

    settings = Settings.from_env()
    assert settings.platform_secret == "platform-secret"
    assert settings.model_api_key == "model-key"


def test_auth_requires_secret() -> None:
    with pytest.raises(ValueError):
        Settings(auth_mode="bearer")


def test_match_budget_validation() -> None:
    with pytest.raises(ValueError):
        Settings(match_budget_ms=1000, match_reserve_ms=1000)