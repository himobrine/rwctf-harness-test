from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

from app.core.processes import CleanupService, ProcessTracker
from app.core.evidence import EvidenceStore
from app.tools.registry import ToolContext, ToolRegistry


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_process_tracker_kills_group(tmp_path: Path) -> None:
    tracker = ProcessTracker()
    proc = subprocess.Popen(
        ["sleep", "30"],
        start_new_session=True,
    )
    tracker.register(proc.pid, "m1", "c1")
    assert _is_alive(proc.pid)
    killed = tracker.cleanup("m1", "c1")
    assert killed == 1
    proc.wait(timeout=2)
    assert not _is_alive(proc.pid)


def test_process_tracker_persists_and_recovers(tmp_path: Path) -> None:
    registry = tmp_path / "run" / "processes.json"
    proc = subprocess.Popen(
        ["sleep", "30"],
        start_new_session=True,
    )
    tracker = ProcessTracker(persist_path=registry)
    tracker.register(proc.pid, "m1", "c1")
    assert registry.exists()

    recovered = ProcessTracker(persist_path=registry)
    handles = recovered.list_for("m1", "c1")
    assert len(handles) == 1
    assert handles[0].pid == proc.pid

    killed = recovered.cleanup_stale()
    assert killed == 1
    proc.wait(timeout=2)
    assert not _is_alive(proc.pid)
    assert recovered.list_for("m1", "c1") == []


def test_cleanup_removes_only_agent_temp(tmp_path: Path) -> None:
    workspace = tmp_path / "workspaces" / "m1" / "c1"
    workspace.mkdir(parents=True)
    temp_dir = workspace / ".agent_tmp_run"
    temp_dir.mkdir()
    (temp_dir / "leftover").write_text("x")
    keep = workspace / "challenge.txt"
    keep.write_text("keep me")

    service = CleanupService(ProcessTracker(), tmp_path / "workspaces")
    service.cleanup_challenge("m1", "c1", workspace)
    assert not temp_dir.exists()
    assert keep.exists()


def test_tool_timeout_terminates_process(tmp_path: Path) -> None:
    config = tmp_path / "tools.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "default_policy": "deny",
                "tools": {
                    "python": {
                        "enabled": True,
                        "timeout_ms": 200,
                        "cache": False,
                        "network": False,
                        "max_output_bytes": 1024,
                        "args_schema": {
                            "code": {
                                "type": "string",
                                "required": True,
                                "max_length": 2000,
                            }
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    workspace = tmp_path / "workspaces" / "m1" / "c1"
    workspace.mkdir(parents=True)
    tracker = ProcessTracker()
    registry = ToolRegistry(
        config,
        EvidenceStore(tmp_path / "data"),
        tmp_path / "workspaces",
        process_tracker=tracker,
    )
    result = registry.execute(
        "python",
        {"code": "import time; time.sleep(5)"},
        ToolContext(match_id="m1", challenge_id="c1", workspace=workspace),
    )
    assert result.status == "timeout"
    assert result.duration_ms >= 150
    assert tracker.list_for("m1", "c1") == []