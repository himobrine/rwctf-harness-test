from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models.stub import HeuristicModel


def _turn_payload(match_id: str, challenge_id: str, turn: int) -> dict:
    return {
        "type": "turn",
        "match_id": match_id,
        "challenge_id": challenge_id,
        "turn": turn,
        "deadline_ms": 30_000,
        "context": {
            "challenge": {
                "category": "misc",
                "description": "local benchmark",
                "points": 1,
                "flag_format": "flag{...}",
            }
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the deterministic planner over local challenge directories.",
    )
    parser.add_argument("--challenges-dir", required=True)
    parser.add_argument("--data-dir", default="./bench-data")
    parser.add_argument("--turns", type=int, default=20)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--match-id", default="bench")
    args = parser.parse_args()

    root = Path(args.challenges_dir)
    challenges = sorted(path for path in root.iterdir() if path.is_dir())
    if args.limit:
        challenges = challenges[: args.limit]
    if not challenges:
        raise SystemExit(f"no challenge directories under {root}")

    data_dir = Path(args.data_dir)
    results: list[dict] = []
    for challenge_dir in challenges:
        challenge_id = challenge_dir.name
        workspace = data_dir / "workspaces" / args.match_id / challenge_id
        if workspace.exists():
            shutil.rmtree(workspace)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(challenge_dir, workspace)

        settings = Settings(
            data_dir=data_dir,
            tools_config=Path(__file__).resolve().parents[1] / "tools.yaml",
            max_steps_per_turn=5,
            max_steps_per_challenge=60,
            min_step_ms=100,
        )
        app = create_app(settings, model=HeuristicModel())
        started = time.monotonic()
        status = "in_progress"
        turns = 0
        with TestClient(app) as client:
            for turn in range(1, args.turns + 1):
                response = client.post(
                    "/v1/turn",
                    json=_turn_payload(args.match_id, challenge_id, turn),
                )
                if response.status_code != 200:
                    status = f"http_{response.status_code}"
                    break
                body = response.json()
                status = body["status"]
                turns = turn
                if status in {"solved", "gave_up", "error"}:
                    break
        elapsed = time.monotonic() - started
        state = app.state.memory.get(args.match_id, challenge_id)
        results.append(
            {
                "challenge": challenge_id,
                "status": status,
                "turns": turns,
                "steps": state.steps_used if state else 0,
                "seconds": round(elapsed, 3),
                "fact_count": len(state.confirmed_facts) if state else 0,
            }
        )
        print(json.dumps(results[-1], ensure_ascii=False))

    solved = sum(1 for item in results if item["status"] == "solved")
    print(
        json.dumps(
            {
                "total": len(results),
                "solved": solved,
                "gave_up": sum(1 for item in results if item["status"] == "gave_up"),
                "errors": sum(
                    1
                    for item in results
                    if item["status"] not in {"solved", "gave_up"}
                ),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())