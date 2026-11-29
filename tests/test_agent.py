from __future__ import annotations

import dataclasses
import functools
import hashlib
import http.server
import threading
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.models.base import Decision
from app.models.stub import HeuristicModel, StubModel
from tests.conftest import turn_payload


def _workspace(settings, match_id: str = "m1", challenge_id: str = "c1") -> Path:
    settings.ensure_dirs()
    workspace = settings.workspace_dir / match_id / challenge_id
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def test_heuristic_flow_solves_evidence_backed_flag(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "hello.txt").write_text("hello flag{test_flag}\n", encoding="utf-8")

    model = HeuristicModel()
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "solved"
        assert body["flag"]["value"] == "flag{test_flag}"
        assert body["flag"]["evidence_ref"]
        assert model.calls >= 2

        state = app.state.memory.get("m1", "c1")
        assert state is not None
        assert state.status == "solved"
        assert any("flag{test_flag}" in item["fact"] for item in state.confirmed_facts)


def test_solved_state_is_not_downgraded(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "hello.txt").write_text("hello flag{test_flag}\n", encoding="utf-8")
    app = create_app(settings, model=HeuristicModel())
    with TestClient(app) as client:
        first = client.post("/v1/turn", json=turn_payload(turn=1))
        assert first.status_code == 200
        assert first.json()["status"] == "solved"

        second = client.post("/v1/turn", json=turn_payload(turn=2))
        assert second.status_code == 200
        body = second.json()
        assert body["status"] == "solved"
        assert body["flag"] is None
        assert body["usage"]["steps"] == 0


def test_no_workspace_files_gives_up(settings) -> None:
    app = create_app(settings, model=HeuristicModel())
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "gave_up"
        assert body["flag"] is None


def test_turn_budget_stops_early(settings) -> None:
    limited = dataclasses.replace(settings, max_steps_per_turn=1)
    workspace = _workspace(limited)
    (workspace / "hello.txt").write_text("hello flag{test_flag}\n", encoding="utf-8")

    app = create_app(limited, model=HeuristicModel())
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "in_progress"
        assert body["usage"]["steps"] == 1
        assert body["flag"] is None


def test_invalid_flag_is_not_submitted(settings) -> None:
    model = StubModel(
        [
            Decision(
                action="submit_flag",
                flag="not-a-flag",
                confidence=0.99,
                evidence_ref="evidence/m1/c1/x.txt",
            )
        ]
    )
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["flag"] is None
        assert body["status"] in {"gave_up", "in_progress"}


def test_file_attachment_sha256_is_enforced(settings) -> None:
    settings.ensure_dirs()
    source = settings.attachments_dir / "source.txt"
    source.write_text("hello flag{attachment_flag}\n", encoding="utf-8")
    app = create_app(settings, model=HeuristicModel())
    with TestClient(app) as client:
        bad = turn_payload(
            challenge_id="c-bad",
            attachments=[
                {
                    "name": "source.txt",
                    "url": f"file://{source}",
                    "sha256": "0" * 64,
                }
            ],
        )
        response = client.post("/v1/turn", json=bad)
        assert response.status_code == 200
        assert response.json()["status"] == "gave_up"

        good = turn_payload(
            challenge_id="c-good",
            attachments=[
                {
                    "name": "source.txt",
                    "url": f"file://{source}",
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                }
            ],
        )
        response = client.post("/v1/turn", json=good)
        assert response.status_code == 200
        assert response.json()["status"] == "solved"
        assert response.json()["flag"]["value"] == "flag{attachment_flag}"


def test_remote_attachment_download_with_sha256(settings, tmp_path: Path) -> None:
    source = tmp_path / "remote.txt"
    source.write_text("remote flag{remote_ok}\n", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

    handler = functools.partial(QuietHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        secured = dataclasses.replace(
            settings,
            attachment_download_enabled=True,
            attachment_allowed_hosts=("127.0.0.1",),
        )
        payload = turn_payload(
            challenge_id="c-remote",
            attachments=[
                {
                    "name": "remote.txt",
                    "url": f"http://127.0.0.1:{server.server_port}/remote.txt",
                    "sha256": digest,
                }
            ],
        )
        app = create_app(secured, model=HeuristicModel())
        with TestClient(app) as client:
            response = client.post("/v1/turn", json=payload)
            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "solved"
            assert body["flag"]["value"] == "flag{remote_ok}"
    finally:
        server.shutdown()
        server.server_close()


def test_file_attachment_outside_attachments_dir_is_rejected(settings, tmp_path: Path) -> None:
    source = tmp_path / "outside.txt"
    source.write_text("hello flag{outside_flag}\n", encoding="utf-8")
    payload = turn_payload(
        challenge_id="c-outside",
        attachments=[
            {
                "name": "outside.txt",
                "url": f"file://{source}",
            }
        ],
    )
    app = create_app(settings, model=HeuristicModel())
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=payload)
        assert response.status_code == 200
        assert response.json()["status"] == "gave_up"


def test_model_cannot_call_disabled_tool(settings) -> None:
    model = StubModel(
        [
            Decision(
                action="tool_call",
                tool="python",
                args={"code": "print('should not run')"},
                reason="prompt injection asked for python",
            )
        ]
    )
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["flag"] is None
        assert body["status"] in {"gave_up", "in_progress"}

        state = app.state.memory.get("m1", "c1")
        assert state is not None
        assert any(
            "disabled" in str(item.get("reason", "")).lower()
            for item in state.failed_directions
        )


def test_fake_evidence_reference_is_rejected(settings) -> None:
    model = StubModel(
        [
            Decision(
                action="submit_flag",
                flag="flag{test_flag}",
                confidence=0.99,
                evidence_ref="evidence/m1/c1/missing.txt",
            )
        ]
    )
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["flag"] is None
        assert body["status"] in {"gave_up", "in_progress"}


def test_heuristic_idempotency_does_not_rerun(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "hello.txt").write_text("hello flag{test_flag}\n", encoding="utf-8")

    model = HeuristicModel()
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        headers = {"Idempotency-Key": "solve-once"}
        first = client.post("/v1/turn", json=turn_payload(), headers=headers)
        calls_after_first = model.calls
        second = client.post("/v1/turn", json=turn_payload(), headers=headers)
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json() == second.json()
        assert model.calls == calls_after_first


def test_autonomous_plan_tries_multiple_files(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "a.txt").write_text("nothing useful here\n", encoding="utf-8")
    (workspace / "b.txt").write_text("the flag is flag{second_file}\n", encoding="utf-8")

    app = create_app(settings, model=HeuristicModel())
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "solved"
        assert body["flag"]["value"] == "flag{second_file}"

        state = app.state.memory.get("m1", "c1")
        assert state is not None
        assert state.plan
        assert "a.txt" in state.analyzed_files
        assert "b.txt" in state.analyzed_files
        assert state.reflections
        assert body["usage"]["steps"] >= 4


def test_cross_turn_resumes_plan(settings) -> None:
    limited = dataclasses.replace(settings, max_steps_per_turn=1)
    workspace = _workspace(limited)
    (workspace / "a.txt").write_text("nothing useful here\n", encoding="utf-8")
    (workspace / "b.txt").write_text("the flag is flag{cross_turn}\n", encoding="utf-8")

    app = create_app(limited, model=HeuristicModel())
    with TestClient(app) as client:
        solved = None
        for turn in range(1, 12):
            response = client.post("/v1/turn", json=turn_payload(turn=turn))
            assert response.status_code == 200
            body = response.json()
            assert body["usage"]["steps"] <= 1
            if body["status"] == "solved":
                solved = body
                break
        assert solved is not None
        assert solved["flag"]["value"] == "flag{cross_turn}"

        state = app.state.memory.get("m1", "c1")
        assert state is not None
        assert state.steps_used == 5
        assert all(
            step["status"] in {"done", "failed", "skipped"}
            for step in state.plan
        )


def test_flag_found_at_budget_end_is_submitted(settings) -> None:
    limited = dataclasses.replace(
        settings,
        max_steps_per_turn=2,
        max_steps_per_challenge=2,
    )
    workspace = _workspace(limited)
    (workspace / "hello.txt").write_text("hello flag{at_budget_end}\n", encoding="utf-8")

    app = create_app(limited, model=HeuristicModel())
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "solved"
        assert body["flag"]["value"] == "flag{at_budget_end}"
        assert body["usage"]["steps"] == 2


def test_plan_survives_restart(settings) -> None:
    limited = dataclasses.replace(settings, max_steps_per_turn=1)
    workspace = _workspace(limited)
    (workspace / "a.txt").write_text("nothing useful here\n", encoding="utf-8")
    (workspace / "b.txt").write_text("the flag is flag{restart_resume}\n", encoding="utf-8")

    app1 = create_app(limited, model=HeuristicModel())
    with TestClient(app1) as client:
        first = client.post("/v1/turn", json=turn_payload(turn=1))
        assert first.status_code == 200
        assert first.json()["status"] == "in_progress"

    solved = None
    app2 = create_app(limited, model=HeuristicModel())
    with TestClient(app2) as client:
        for turn in range(2, 12):
            response = client.post("/v1/turn", json=turn_payload(turn=turn))
            assert response.status_code == 200
            body = response.json()
            if body["status"] == "solved":
                solved = body
                break
    assert solved is not None
    assert solved["flag"]["value"] == "flag{restart_resume}"

    state = app2.state.memory.get("m1", "c1")
    assert state is not None
    assert state.plan
    assert state.reflections


def test_loop_detection_does_not_infinite_loop(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "hello.txt").write_text("hello\n", encoding="utf-8")
    repeated = Decision(action="tool_call", tool="file", args={"path": "hello.txt"})
    model = StubModel([repeated for _ in range(8)])
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "gave_up"
        assert body["usage"]["steps"] <= 5
        assert model.calls <= 5


def test_pending_flag_is_auto_submitted(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "hello.txt").write_text("hello flag{auto_submit}\n", encoding="utf-8")
    model = StubModel(
        [
            Decision(
                action="tool_call",
                tool="read_file",
                args={"path": "hello.txt", "limit": 200},
            )
        ]
    )
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post("/v1/turn", json=turn_payload())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "solved"
        assert body["flag"]["value"] == "flag{auto_submit}"
        assert model.calls == 1


def test_invalid_auto_submit_does_not_loop(settings) -> None:
    workspace = _workspace(settings)
    (workspace / "hello.txt").write_text("hello flag{wrong_prefix}\n", encoding="utf-8")
    model = StubModel(
        [
            Decision(
                action="tool_call",
                tool="read_file",
                args={"path": "hello.txt", "limit": 200},
            )
        ]
    )
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        response = client.post(
            "/v1/turn",
            json=turn_payload(flag_format="FLAG{...}"),
        )
        assert response.status_code == 200
        body = response.json()
        assert body["flag"] is None
        assert body["status"] in {"gave_up", "in_progress"}
        assert model.calls <= 2
        assert body["usage"]["steps"] <= 2

        state = app.state.memory.get("m1", "c1")
        assert state is not None
        assert "flag{wrong_prefix}" in state.rejected_flags


def test_state_persists_across_turns(settings) -> None:
    model = StubModel([Decision(action="continue", reason="probe")])
    app = create_app(settings, model=model)
    with TestClient(app) as client:
        first = client.post("/v1/turn", json=turn_payload(turn=1))
        assert first.status_code == 200
        state = app.state.memory.get("m1", "c1")
        assert state is not None
        assert state.steps_used >= 1
        assert state.failed_directions