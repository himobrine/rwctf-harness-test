from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.core.evidence import EvidenceStore
from app.tools.registry import ToolContext, ToolRegistry
from tests.conftest import ROOT


@pytest.fixture
def tool_env(tmp_path: Path):
    workspace = tmp_path / "workspaces" / "m1" / "c1"
    workspace.mkdir(parents=True)
    (workspace / "hello.txt").write_text("hello flag{test_flag}\n", encoding="utf-8")
    evidence = EvidenceStore(tmp_path / "data")
    registry = ToolRegistry(ROOT / "tools.yaml", evidence, tmp_path / "workspaces")
    context = ToolContext(match_id="m1", challenge_id="c1", workspace=workspace)
    return registry, evidence, context, workspace


def test_file_and_strings_envelope(tool_env) -> None:
    if shutil.which("file") is None or shutil.which("strings") is None:
        pytest.skip("file/strings are not installed")

    registry, evidence, context, _ = tool_env
    file_result = registry.execute("file", {"path": "hello.txt"}, context)
    assert file_result.status == "ok"
    assert file_result.raw_ref
    assert evidence.read_text(file_result.raw_ref).strip()

    strings_result = registry.execute(
        "strings",
        {"path": "hello.txt", "min_len": 4},
        context,
    )
    assert strings_result.status == "ok"
    assert strings_result.raw_ref
    combined = "\n".join(strings_result.key_findings)
    assert "flag{test_flag}" in combined

    read_file_result = registry.execute(
        "read_file",
        {"path": "hello.txt", "offset": 0, "limit": 200},
        context,
    )
    assert read_file_result.status == "ok"
    assert "flag{test_flag}" in read_file_result.summary
    assert read_file_result.raw_ref

    read_result = registry.execute(
        "read_evidence",
        {"ref": strings_result.raw_ref, "offset": 0, "limit": 200},
        context,
    )
    assert read_result.status == "ok"
    assert "hello" in read_result.summary


def test_disabled_tool_is_denied(tool_env) -> None:
    registry, _, context, _ = tool_env
    result = registry.execute("python", {"code": "print(1)"}, context)
    assert result.status == "denied"
    assert "disabled" in result.summary


def test_path_escape_is_rejected(tool_env) -> None:
    registry, _, context, _ = tool_env
    result = registry.execute("file", {"path": "../../etc/passwd"}, context)
    assert result.status == "error"
    assert "escapes" in result.summary


def test_unknown_argument_is_rejected(tool_env) -> None:
    registry, _, context, _ = tool_env
    result = registry.execute(
        "file",
        {"path": "hello.txt", "unexpected": True},
        context,
    )
    assert result.status == "error"
    assert "unknown arguments" in result.summary


def test_tool_cache_marks_hit(tool_env) -> None:
    if shutil.which("strings") is None:
        pytest.skip("strings is not installed")

    registry, _, context, _ = tool_env
    first = registry.execute("strings", {"path": "hello.txt"}, context)
    second = registry.execute("strings", {"path": "hello.txt"}, context)
    assert first.status == "ok"
    assert second.status == "ok"
    assert second.cached is True


def test_tool_cache_invalidates_when_file_changes(tool_env) -> None:
    if shutil.which("strings") is None:
        pytest.skip("strings is not installed")

    registry, _, context, workspace = tool_env
    first = registry.execute("strings", {"path": "hello.txt"}, context)
    assert first.status == "ok"
    assert first.cached is False

    (workspace / "hello.txt").write_text("changed flag{changed}\n", encoding="utf-8")
    second = registry.execute("strings", {"path": "hello.txt"}, context)
    assert second.status == "ok"
    assert second.cached is False
    assert "changed" in second.summary


def test_bwrap_sandbox_backend(tool_env) -> None:
    if shutil.which("bwrap") is None:
        pytest.skip("bwrap is not installed")
    _, evidence, context, workspace = tool_env
    registry = ToolRegistry(
        ROOT / "tools.yaml",
        evidence,
        workspace.parent,
        sandbox_backend="bwrap",
    )
    result = registry.execute("file", {"path": "hello.txt"}, context)
    if result.status != "ok":
        pytest.skip(f"bwrap unavailable in this environment: {result.summary}")
    assert "ASCII" in result.summary or "text" in result.summary.lower()


def test_tool_environment_does_not_expose_model_key(tmp_path: Path) -> None:
    config = tmp_path / "tools.yaml"
    config.write_text(
        """
version: 1
default_policy: deny
tools:
  python:
    enabled: true
    timeout_ms: 5000
    cache: false
    network: false
    max_output_bytes: 4096
    args_schema:
      code:
        type: string
        required: true
        max_length: 2000
""".strip(),
        encoding="utf-8",
    )
    workspace = tmp_path / "workspaces" / "m1" / "c1"
    workspace.mkdir(parents=True)
    registry = ToolRegistry(config, EvidenceStore(tmp_path / "data"), tmp_path / "workspaces")
    result = registry.execute(
        "python",
        {"code": "import os; print(os.environ.get('MODEL_API_KEY', 'MISSING'))"},
        ToolContext(match_id="m1", challenge_id="c1", workspace=workspace),
    )
    assert result.status == "ok"
    assert "MISSING" in result.summary


def test_evidence_path_traversal_is_rejected(tool_env) -> None:
    registry, _, context, _ = tool_env
    result = registry.execute(
        "read_evidence",
        {"ref": "../outside.txt"},
        context,
    )
    assert result.status == "error"