# Benchmarks and E2E harness

This directory is intentionally empty of datasets. Download/verify each
dataset's license and place challenge directories under a local path.

## B3: local subset

```bash
python3 scripts/bench.py \
  --challenges-dir /path/to/ctf-subset \
  --data-dir ./bench-data \
  --turns 20
```

Each immediate subdirectory is one challenge workspace. The deterministic
planner is used, so this measures tool/loop behavior without model cost.
For model-driven runs, set `MODEL_*` env vars and use the HTTP endpoint with
your dataset runner instead.

Recommended subsets:

- DeepRed checkpoints (capability diagnostic; its Kali terminal is not the
  harness contract)
- CTFTiny
- A small hand-picked subset of RWCTF past challenges with local Docker targets

Record:

- status (`solved` / `gave_up` / error)
- turns, steps, wall time
- structured trace coverage
- stuck rate (`gave_up` with no confirmed facts)

## B4: soak / scale

```bash
# 1 hour, 10 concurrent clients
python3 scripts/soak.py --duration 3600 --concurrency 10

# 5 hours
python3 scripts/soak.py --duration 18000 --concurrency 10
```

Use a staging endpoint with a real TLS reverse proxy. Watch:

- `agent_request_latency_ms{quantile="0.95"}`
- `agent_turns_total{status="gave_up"}`
- `agent_rate_limited_total`
- process RSS, `data/evidence` size, log rotation, SQLite size
- model token/cost if a real model is enabled

## B5: security baseline

```bash
python3 scripts/security_smoke.py --base-url https://... --secret "$SECRET"
```

The baseline checks health, auth, nonce echo, malformed/oversized bodies, and
rate limiting. It does not replace a prompt-injection red-team exercise; use
adversarial challenge files/outputs to exercise tool policy, secret isolation,
egress, and flag validation.

## Latest local result

The pytest suite is the source of truth for code-level regressions:

```bash
python3 -m pytest -q
```