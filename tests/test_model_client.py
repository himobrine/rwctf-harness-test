from __future__ import annotations

from app.models.openai_compat import OpenAICompatModel


def test_load_json_strips_markdown_fences() -> None:
    data = OpenAICompatModel._load_json('```json\n{"action": "give_up", "reason": "done"}\n```')
    assert data["action"] == "give_up"


def test_load_json_extracts_object_from_text() -> None:
    data = OpenAICompatModel._load_json('prefix {"action": "tool_call"} suffix')
    assert data["action"] == "tool_call"