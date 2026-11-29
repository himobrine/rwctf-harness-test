from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx


def _extract(payload: dict, key: str) -> str:
    if key in payload:
        return str(payload[key])
    data = payload.get("data")
    if isinstance(data, dict) and key in data:
        return str(data[key])
    raise SystemExit(f"response did not contain {key!r}: {payload}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Register a harness endpoint with the platform API.",
    )
    parser.add_argument("--api-base-url", required=True)
    parser.add_argument("--endpoint-url", required=True)
    parser.add_argument("--harness-name", default="rwctf-agent")
    parser.add_argument("--fighter-id", default="")
    parser.add_argument("--claim-code", default="")
    parser.add_argument("--credentials-file", default="~/.rwctf/credentials.json")
    parser.add_argument("--enter-json", default="", help="optional JSON file for /api/enter")
    parser.add_argument("--sandbox-attested", action="store_true", default=True)
    parser.add_argument("--api-token", default=os.getenv("PLATFORM_API_TOKEN", ""))
    args = parser.parse_args()

    headers = {"Content-Type": "application/json"}
    if args.api_token:
        headers["Authorization"] = f"Bearer {args.api_token}"

    credentials_path = Path(args.credentials_file).expanduser()
    fighter_id = args.fighter_id
    claim_code = args.claim_code

    with httpx.Client(base_url=args.api_base_url, timeout=30.0) as client:
        if not fighter_id or not claim_code:
            if args.enter_json:
                enter_payload = json.loads(Path(args.enter_json).read_text(encoding="utf-8"))
            else:
                enter_payload = {"harness_name": args.harness_name}
            response = client.post("/api/enter", headers=headers, json=enter_payload)
            response.raise_for_status()
            body = response.json()
            fighter_id = _extract(body, "fighter_id")
            claim_code = _extract(body, "claim_code")
            credentials_path.parent.mkdir(parents=True, exist_ok=True)
            credentials_path.write_text(
                json.dumps(
                    {"fighter_id": fighter_id, "claim_code": claim_code},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            os.chmod(credentials_path, 0o600)
            print(f"saved credentials to {credentials_path}")

        registration = {
            "fighter_id": fighter_id,
            "claim_code": claim_code,
            "url": args.endpoint_url,
            "harness_name": args.harness_name,
            "sandbox_attested": bool(args.sandbox_attested),
        }
        response = client.post(
            "/api/fighters/endpoint",
            headers=headers,
            json=registration,
        )
        response.raise_for_status()
        print(json.dumps(response.json(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())