from __future__ import annotations

import json

from app.core.state import AgentState


def _brief(items: list[str], limit: int) -> str:
    text = " | ".join(item for item in items if item)
    return text[:limit]


def compress_state(state: AgentState, max_chars: int = 6000) -> str:
    """Deterministic memory compression.

    Keeps facts, failed directions, evidence references and recent
    reflections; drops older observations.  This is intentionally
    model-free so compression never blocks the deadline.
    """
    state.confirmed_facts = state.confirmed_facts[-20:]
    state.failed_directions = state.failed_directions[-10:]
    state.reflections = state.reflections[-10:]
    state.observations = state.observations[-10:]
    state.discovered_files = state.discovered_files[-50:]
    state.analyzed_files = state.analyzed_files[-50:]
    state.action_counts = dict(list(state.action_counts.items())[-100:])

    plan_done = sum(
        1
        for step in state.plan
        if step.get("status") in {"done", "failed", "skipped"}
    )
    facts = [
        str(item.get("fact", "")) for item in state.confirmed_facts[-10:]
    ]
    failures = [
        f"{item.get('direction')}: {item.get('reason')}"
        for item in state.failed_directions[-5:]
    ]
    evidence_refs: list[str] = []
    for item in state.confirmed_facts:
        ref = item.get("evidence_ref")
        if ref and ref not in evidence_refs:
            evidence_refs.append(str(ref))
    for observation in state.observations[-5:]:
        ref = observation.get("raw_ref")
        if ref and ref not in evidence_refs:
            evidence_refs.append(str(ref))

    parts: list[str] = []
    if state.current_goal:
        parts.append(f"goal: {state.current_goal}")
    if state.strategy:
        parts.append(f"strategy: {state.strategy}")
    if state.plan:
        parts.append(f"plan: {plan_done}/{len(state.plan)} steps complete")
    if facts:
        parts.append("facts: " + _brief(facts, 2000))
    if failures:
        parts.append("failed: " + _brief(failures, 1200))
    if state.reflections:
        parts.append("reflections: " + _brief(state.reflections[-4:], 1200))
    if state.analyzed_files:
        parts.append("analyzed: " + _brief(state.analyzed_files[-10:], 800))
    if evidence_refs:
        parts.append("evidence_refs: " + _brief(evidence_refs[-10:], 800))

    state.summary = " | ".join(parts)[: max(200, int(max_chars))]
    return state.summary


def maybe_compress(state: AgentState, threshold_bytes: int) -> bool:
    raw = json.dumps(state.to_dict(), ensure_ascii=False)
    if len(raw.encode("utf-8")) <= max(1, int(threshold_bytes)):
        return False
    compress_state(state, max_chars=max(1000, threshold_bytes // 2))
    return True