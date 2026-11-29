from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
import uuid
from collections import Counter

import httpx


def _percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(quantile * len(ordered)) - 1))
    return ordered[index]


async def _one(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    match_id: str,
    challenge_id: str,
    turn: int,
    deadline_ms: int,
) -> tuple[int, float, str]:
    payload = {
        "type": "turn",
        "match_id": match_id,
        "challenge_id": challenge_id,
        "turn": turn,
        "deadline_ms": deadline_ms,
        "context": {
            "challenge": {
                "category": "misc",
                "description": "soak test",
                "points": 1,
                "flag_format": "flag{...}",
            }
        },
    }
    headers = {
        **headers,
        "Idempotency-Key": f"{match_id}:{challenge_id}:{turn}",
    }
    started = time.monotonic()
    try:
        response = await client.post("/v1/turn", json=payload, headers=headers)
        elapsed = (time.monotonic() - started) * 1000.0
        status = "unknown"
        try:
            status = str(response.json().get("status", "unknown"))
        except json.JSONDecodeError:
            pass
        return response.status_code, elapsed, status
    except httpx.HTTPError as exc:
        elapsed = (time.monotonic() - started) * 1000.0
        return 0, elapsed, type(exc).__name__


async def main_async(args: argparse.Namespace) -> int:
    headers = {"Content-Type": "application/json"}
    if args.secret:
        headers["Authorization"] = f"Bearer {args.secret}"

    deadline = time.monotonic() + args.duration
    semaphore = asyncio.Semaphore(args.concurrency)
    latencies: list[float] = []
    statuses: Counter[str] = Counter()
    http_codes: Counter[int] = Counter()
    errors = 0

    async with httpx.AsyncClient(base_url=args.base_url, timeout=args.timeout) as client:
        tasks: list[asyncio.Task] = []

        async def worker(index: int) -> None:
            nonlocal errors
            match_id = f"{args.match_prefix}-{index % args.matches}"
            challenge_id = f"c-{index % args.challenges}"
            turn = 1
            while time.monotonic() < deadline:
                async with semaphore:
                    code, elapsed, status = await _one(
                        client,
                        args.base_url,
                        headers,
                        match_id,
                        challenge_id,
                        turn,
                        args.deadline_ms,
                    )
                latencies.append(elapsed)
                http_codes[code] += 1
                statuses[status] += 1
                if code == 0 or code >= 500:
                    errors += 1
                turn += 1

        for index in range(args.concurrency):
            tasks.append(asyncio.create_task(worker(index)))
        await asyncio.gather(*tasks)

    total = len(latencies)
    print(
        json.dumps(
            {
                "requests": total,
                "errors": errors,
                "http_codes": dict(http_codes),
                "statuses": dict(statuses),
                "latency_ms": {
                    "p50": round(statistics.median(latencies), 2) if latencies else 0,
                    "p95": round(_percentile(latencies, 0.95), 2),
                    "p99": round(_percentile(latencies, 0.99), 2),
                    "max": round(max(latencies), 2) if latencies else 0,
                },
            },
            ensure_ascii=False,
        )
    )
    return 0 if errors == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Soak-test a harness endpoint.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--secret", default="")
    parser.add_argument("--duration", type=int, default=60, help="seconds")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--matches", type=int, default=5)
    parser.add_argument("--challenges", type=int, default=10)
    parser.add_argument("--deadline-ms", type=int, default=10_000)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--match-prefix", default=f"soak-{uuid.uuid4().hex[:8]}")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())