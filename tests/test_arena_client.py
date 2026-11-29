from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.arena.client import ArenaAuthError, ArenaClient, ArenaError


def _handler(request: httpx.Request) -> httpx.Response:
    assert request.headers.get("Authorization") == "Bearer test-token"
    path = request.url.path
    if path == "/openapi/v1/challenges/help":
        return httpx.Response(200, json={"workflow": ["start", "files", "submit"]})
    if path == "/openapi/v1/challenges":
        return httpx.Response(
            200,
            json={
                "challenges": [
                    {
                        "unique_code": "c1",
                        "name": "Test",
                        "category": "misc",
                        "description": "hello",
                        "points": 100,
                        "flag_format": "flag{...}",
                        "status": "open",
                    }
                ]
            },
        )
    if path == "/openapi/v1/challenges/start":
        return httpx.Response(
            200,
            json={"target": {"host": "10.201.0.9", "port": 8080}},
        )
    if path == "/openapi/v1/challenges/files":
        return httpx.Response(
            200,
            json={"files": [{"name": "a.txt", "path": "handouts/a.txt"}]},
        )
    if path == "/handouts/a.txt":
        return httpx.Response(
            200,
            content=b"flag{arena}",
            headers={"content-type": "text/plain"},
        )
    if path == "/openapi/v1/challenges/submit":
        return httpx.Response(200, json={"accepted": True})
    if path == "/openapi/v1/challenges/finish":
        return httpx.Response(200, json={"finished": True})
    return httpx.Response(404, json={"code": "not_found"})


def test_arena_client_workflow(tmp_path: Path) -> None:
    client = ArenaClient(
        "http://arena.test",
        "test-token",
        transport=httpx.MockTransport(_handler),
    )
    assert client.help()["workflow"][0] == "start"
    challenges = client.list_challenges()
    assert challenges[0].unique_code == "c1"
    assert challenges[0].flag_format == "flag{...}"

    started = client.start("c1")
    assert started["target"]["host"] == "10.201.0.9"

    files = client.files("c1")
    assert files[0].name == "a.txt"
    destination = client.download(files[0], tmp_path / "a.txt", "c1")
    assert destination.read_bytes() == b"flag{arena}"

    assert client.submit("c1", "flag{arena}")["accepted"] is True
    assert client.finish()["finished"] is True
    client.close()


def test_arena_auth_error_does_not_leak_token() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"code": "invalid_token", "message": "missing or invalid solver token"},
        )

    client = ArenaClient(
        "http://arena.test",
        "super-secret-token",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ArenaAuthError) as exc:
        client.list_challenges()
    assert "super-secret-token" not in str(exc.value)
    client.close()


def test_arena_entries_completion_and_text_submit() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer test-token"
        path = request.url.path
        if path == "/openapi/v1/challenges":
            return httpx.Response(
                200,
                json={
                    "challenges": [
                        {
                            "unique_code": "w1",
                            "title": "Done",
                            "is_completed": True,
                            "correct_flag_count": 1,
                        }
                    ]
                },
            )
        if path == "/openapi/v1/challenges/files":
            return httpx.Response(
                200,
                json={
                    "entries": [
                        {
                            "name": "a.txt",
                            "path": "handouts/a.txt",
                            "url": "http://arena.test/handouts/a.txt",
                            "size": 1,
                        }
                    ]
                },
            )
        if path == "/openapi/v1/challenges/submit":
            seen["submit"] = json.loads(request.content)
            return httpx.Response(200, json={"correct": True})
        if path == "/openapi/v1/challenges/close":
            return httpx.Response(200, json={"closed": True})
        return httpx.Response(404)

    client = ArenaClient(
        "http://arena.test",
        "test-token",
        transport=httpx.MockTransport(handler),
    )
    challenges = client.list_challenges()
    assert challenges[0].solved is True
    files = client.files("w1")
    assert files[0].name == "a.txt"
    assert client.submit_value("w1", "text", "YmFzZTY0")["correct"] is True
    assert seen["submit"]["kind"] == "text"
    assert seen["submit"]["value"] == "YmFzZTY0"
    assert client.close_environment("w1")["closed"] is True
    client.close()


def test_arena_error_payload() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"code": "duplicate", "message": "already counted"})

    client = ArenaClient(
        "http://arena.test",
        "test-token",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ArenaError) as exc:
        client.submit("c1", "flag{x}")
    assert exc.value.status_code == 409
    assert exc.value.code == "duplicate"
    client.close()