from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import BadRequest
from app.core.evidence import EvidenceStore
from app.core.memory import MemoryStore
from app.storage.db import Database


def test_memory_round_trip_and_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "memory.db"
    db = Database(db_path)
    db.init_schema()
    store = MemoryStore(db)
    state = store.get_or_create("m1", "c1")
    state.record_fact("target is Flask", "evidence/m1/c1/a.txt", 0.9)
    state.record_failure("sqli", "parameterized queries", steps=2)
    store.save(state)
    db.close()

    db2 = Database(db_path)
    db2.init_schema()
    store2 = MemoryStore(db2)
    loaded = store2.get("m1", "c1")
    assert loaded is not None
    assert loaded.confirmed_facts[0]["fact"] == "target is Flask"
    assert loaded.failed_directions[0]["direction"] == "sqli"
    db2.close()


def test_evidence_round_trip_and_path_safety(tmp_path: Path) -> None:
    db = Database(tmp_path / "memory.db")
    db.init_schema()
    evidence = EvidenceStore(tmp_path / "data", db)
    ref = evidence.save("m1", "c1", b"hello flag{test}\n")
    assert evidence.read_text(ref) == "hello flag{test}\n"
    assert evidence.read_text(ref, offset=6, limit=4) == "flag"

    with pytest.raises(BadRequest):
        evidence.read("../etc/passwd")
    with pytest.raises(BadRequest):
        evidence.read("evidence/../../etc/passwd")
    db.close()


def test_evidence_cleanup_ttl_and_budget(tmp_path: Path) -> None:
    import os
    import time

    db = Database(tmp_path / "memory.db")
    db.init_schema()
    evidence = EvidenceStore(tmp_path / "data", db)
    ref = evidence.save("m1", "c1", b"old evidence")
    path = tmp_path / "data" / ref
    old = time.time() - 10_000
    os.utime(path, (old, old))

    result = evidence.cleanup(ttl_seconds=1, max_bytes=10_000_000, min_age_seconds=0)
    assert result["deleted"] == 1
    assert not path.exists()
    assert db.query_one("SELECT ref FROM evidence WHERE ref = ?", (ref,)) is None

    ref2 = evidence.save("m1", "c2", b"x" * 100)
    path2 = tmp_path / "data" / ref2
    os.utime(path2, (old, old))
    result = evidence.cleanup(ttl_seconds=999_999, max_bytes=10, min_age_seconds=0)
    assert result["deleted"] == 1
    assert not path2.exists()
    db.close()


def test_memory_facts_are_deduplicated(tmp_path: Path) -> None:
    db = Database(tmp_path / "memory.db")
    db.init_schema()
    store = MemoryStore(db)
    state = store.get_or_create("m1", "c1")
    state.record_fact("same fact")
    state.record_fact("same fact")
    assert len(state.confirmed_facts) == 1
    db.close()