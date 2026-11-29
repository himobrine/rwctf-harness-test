from __future__ import annotations

import argparse
import json
import sys
import uuid

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test an RWCTF harness endpoint.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--secret", default="")
    parser.add_argument("--match-id", default="smoke-match")
    parser.add_argument("--challenge-id", default="smoke-challenge")
    args = parser.parse_args()

    headers = {"Content-Type": "application/json"}
    if args.secret:
        headers["Authorization"] = f"Bearer {args.secret}"

    nonce = uuid.uuid4().hex
    with httpx.Client(base_url=args.base_url, timeout=30.0) as client:
        challenge = client.post(
            "/v1/challenge",
            headers=headers,
            json={
                "type": "challenge",
                "match_id": args.match_id,
                "challenge_id": args.challenge_id,
                "nonce": nonce,
                "deadline_ms": 5000,
            },
        )
        challenge.raise_for_status()
        assert challenge.json().get("nonce") == nonce, "challenge nonce was not echoed"
        print("challenge: ok")

        payload = {
            "type": "turn",
            "match_id": args.match_id,
            "challenge_id": args.challenge_id,
            "turn": 1,
            "deadline_ms": 10000,
            "context": {
                "challenge": {
                    "category": "misc",
                    "description": "smoke test",
                    "points": 1,
                    "flag_format": "flag{...}",
                }
            },
        }
        turn_headers = {**headers, "Idempotency-Key": f"{args.match_id}:{args.challenge_id}:1"}
        first = client.post("/v1/turn", headers=turn_headers, json=payload)
        first.raise_for_status()
        body = first.json()
        assert body.get("type") == "turn_result", body
        assert body.get("status") in {"in_progress", "solved", "gave_up", "error"}, body
        print(f"turn: ok ({body.get('status')}, trace={body.get('trace_id')})")

        second = client.post("/v1/turn", headers=turn_headers, json=payload)
        second.raise_for_status()
        assert second.json() == body, "duplicate idempotency key did not return the cached result"
        print("idempotency: ok")

    print(json.dumps({"ok": True}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())