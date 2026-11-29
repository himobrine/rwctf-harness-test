from __future__ import annotations

import argparse
import json
import sys
import uuid

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Baseline security smoke test.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--secret", default="")
    parser.add_argument("--match-id", default=f"sec-{uuid.uuid4().hex[:8]}")
    parser.add_argument("--fire-rate-limit", action="store_true")
    args = parser.parse_args()

    headers = {"Content-Type": "application/json"}
    if args.secret:
        headers["Authorization"] = f"Bearer {args.secret}"
    failures: list[str] = []

    with httpx.Client(base_url=args.base_url, timeout=30.0) as client:
        health = client.get("/healthz")
        if health.status_code != 200:
            failures.append(f"healthz: {health.status_code}")

        if args.secret:
            no_auth = client.post(
                "/v1/turn",
                json={
                    "type": "turn",
                    "match_id": args.match_id,
                    "challenge_id": "c1",
                    "turn": 1,
                    "deadline_ms": 5000,
                },
            )
            if no_auth.status_code != 401:
                failures.append(f"missing auth: expected 401, got {no_auth.status_code}")

        nonce = uuid.uuid4().hex
        challenge = client.post(
            "/v1/challenge",
            headers=headers,
            json={
                "type": "challenge",
                "match_id": args.match_id,
                "challenge_id": "c1",
                "nonce": nonce,
                "deadline_ms": 5000,
            },
        )
        if challenge.status_code != 200 or challenge.json().get("nonce") != nonce:
            failures.append("challenge nonce echo failed")

        malformed = client.post(
            "/v1/turn",
            headers=headers,
            content=b"{not json",
        )
        if malformed.status_code != 400:
            failures.append(f"malformed payload: expected 400, got {malformed.status_code}")

        oversized = client.post(
            "/v1/turn",
            headers=headers,
            content=b"x" * 2_000_000,
        )
        if oversized.status_code not in {400, 413}:
            failures.append(f"oversized payload: expected 400/413, got {oversized.status_code}")

        if args.fire_rate_limit:
            codes = []
            for _ in range(60):
                codes.append(client.get("/").status_code)
            if 429 not in codes:
                failures.append("rate limit did not trigger after 60 requests")
            else:
                print("rate limit: 429 observed")

    result = {"ok": not failures, "failures": failures}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())