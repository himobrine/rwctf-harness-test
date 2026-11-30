# Runbook

Operational procedures for the M1 harness endpoint.

## 1. Start / stop / restart

```bash
# systemd-style foreground
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# docker compose
docker compose up -d
docker compose logs -f agent
docker compose restart agent
docker compose down
```

Check:

```bash
curl -sS https://<endpoint>/healthz
```

A healthy response is `{"status":"ok","version":"0.1.0"}`.

For a Cyber Arena local-agent run, use the session wrapper so the endpoint and
WireGuard are stopped automatically:

```bash
ARENA_SOLVER_BASE_URL=http://10.201.0.57:8090 \
ARENA_TOKEN_FILE=$HOME/.config/arena/token \
./scripts/arena_session.sh

# Keep infrastructure up for debugging:
KEEP_WG=1 KEEP_AGENT=1 ./scripts/arena_session.sh
```

If running pieces manually, always finish with:

```bash
kill <uvicorn-pid>
wg-quick down arena
```

The local endpoint is a service, not a one-shot solver; it will not stop itself
when the platform attempt ends.

### Harness image

The full-tools image is published to GHCR by GitHub Actions:

```bash
docker pull ghcr.io/<owner>/rwctf-harness:latest

# endpoint
docker run --rm -p 8000:8000 --env-file .env \
  -v "$PWD/data:/app/data" \
  ghcr.io/<owner>/rwctf-harness:latest endpoint

# one-shot Arena solver
docker run --rm --env-file .env \
  -e MODE=solver \
  -e ARENA_SOLVER_BASE_URL=... \
  -e ARENA_SOLVER_TOKEN=... \
  -v "$PWD/data:/app/data" \
  ghcr.io/<owner>/rwctf-harness:latest
```

### Hosted attempt

If the platform starts the container and injects `BENCHMARK_BASE_URL` and
`BENCHMARK_TOKEN`, it enters solver mode automatically and works through the
attempt API until `finish` or `MAX_RUN_SECONDS` (default 5h50m). Each
challenge gets a fair share of the remaining wall clock:

```bash
docker logs -f <container>
```

Look for `=== <unique_code>` blocks, `challenge time slice: Ns`,
`submitted N flag(s)` and the final `finish` response. An early
`attempt token is missing or invalid` means the injected token was rejected
(404 `task_not_found`).

`model_config` shows whether a real model is connected. `configured=true` means
the agent is using the model; `configured=false` means it fell back to the
deterministic planner (which can inspect files but will not solve arbitrary
challenges). A planner `give_up` is advisory only: the scheduler keeps the
challenge alive until its wall-clock slice is exhausted.

CI enforces `< 3,000,000,000` uncompressed bytes (`docker save`). The data
volume must be writable by
UID/GID `10001`:

```bash
sudo chown -R 10001:10001 data
```

Ghidra/angr are intentionally omitted to keep the image under the limit.

## 2. TLS and network

- Terminate TLS at Nginx/Caddy/cloud LB.
- Expose only 443 publicly; keep uvicorn on a private port.
- Set `AUTH_MODE=bearer` or `hmac` and a strong `PLATFORM_SHARED_SECRET`.
- Never use `AUTH_MODE=none` on a public endpoint.
- Optionally allowlist the platform egress IPs at the proxy.
- See `deploy/README.md`, `deploy/nginx.conf` and `deploy/Caddyfile`.
- Set `TRUST_PROXY_HEADERS=true` only when the proxy strips client-supplied
  `X-Forwarded-For`.

## 3. Key rotation

1. Generate a new model/API key.
2. Update the secret in the environment/secret manager.
3. Restart the service (M1 reads secrets at startup).
4. Verify `/healthz` and a synthetic turn.
5. Revoke the old key.
6. Confirm logs/responses/tool environments do not contain the key.

For `PLATFORM_SHARED_SECRET` rotation, coordinate with the platform: the endpoint
will reject requests signed/authorized with the old secret immediately after
restart. Prefer `PLATFORM_SHARED_SECRET_FILE` / `MODEL_API_KEY_FILE` with
Docker or systemd secrets so keys never appear in the process environment.

## 4. Tool policy changes

1. Edit `tools.yaml`.
2. Validate YAML and the argument schemas in a staging environment.
3. Restart the service (M1 loads the policy at startup).
4. Run the tool tests and a red-team prompt-injection check.
5. Confirm disabled tools return `denied` and are not listed to the model.

`curl` is enabled but restricted to the challenge target host; redirects are
disabled to reduce SSRF. Keep it that way unless you add stronger egress
controls. Do not enable `python` or `nmap` without adding the corresponding
sandbox and egress controls. Tool subprocesses use CPU/memory/file rlimits and
run in dedicated process groups; set `SANDBOX_BACKEND=bwrap` for mount/PID/net
namespace isolation.
Tune `TOOL_MEMORY_LIMIT_MB`, `TOOL_CPU_SECONDS`, `TOOL_FILE_SIZE_MB`, and
`TOOL_NOFILE` for your workload.

## 5. Backup / restore

Back up:

```text
data/memory.db
data/evidence/
data/logs/agent.jsonl*
data/run/processes.json
data/workspaces/   # only if you need challenge artifacts
```

SQLite can be copied while the service is stopped, or use `sqlite3 .backup`.
Restore by stopping the service, replacing `data/`, and restarting. Verify:

- memory for a known `match_id + challenge_id` is readable;
- a completed idempotency key returns its cached response;
- stale `in_flight` records become retryable after restart.

## 6. Incident procedures

### 5xx spike

1. Check `unhandled_error` / `model_error` / `tool_call` logs.
2. If model provider is down, confirm `HeuristicModel` fallback or set a fast
   model / disable the provider.
3. If tools time out, lower `MAX_STEPS_PER_TURN` or disable the offending tool.
4. If disk is full, rotate/delete old evidence and logs, then restart.

### Deadline misses

1. Check p95/p99 per event.
2. Lower model timeout (`MODEL_TIMEOUT_SECONDS`) or `MAX_STEPS_PER_TURN`.
3. Ensure `T_reserve` is at least 15% of `deadline_ms`.
4. Check for tools that ignore timeouts or produce huge outputs.

### Cost spike

1. Check token usage and tool call counts per match.
2. Enable `FAST_MODEL_NAME` routing or lower `MAX_STEPS_PER_TURN`.
3. Set a hard budget/alert at the provider.
4. Disable expensive tools and restart.

### Agent loops or makes no progress

1. Inspect `loop_detected`, `agent_step`, `give_up`, and `memory_write` logs.
2. Inspect the persisted `plan`, `reflections`, `action_counts` in SQLite for
   the affected `match_id + challenge_id`.
3. Lower `NO_PROGRESS_LIMIT` or `MAX_STEPS_PER_CHALLENGE` to abandon sooner.
4. If a tool is failing repeatedly, disable it in `tools.yaml` and restart.

### 429 rate limit spike

1. Check `agent_rate_limited_total` and the client IP distribution.
2. Confirm the platform egress IPs and whether `TRUST_PROXY_HEADERS` is correct.
3. Raise `RATE_LIMIT_PER_MINUTE` / `RATE_LIMIT_BURST` only after checking
   capacity; otherwise keep the edge limit.
4. Ensure `/healthz` and `/metrics` remain reachable for operations.

### Metrics and retention

- Scrape `GET /metrics`; protect it with `METRICS_TOKEN` or network policy.
- Alert on:
  - `agent_auth_failures_total`
  - `agent_rate_limited_total`
  - `agent_errors_total`
  - `agent_request_latency_ms{quantile="0.95"}`
  - `agent_turns_total{status="gave_up"}`
- `data/logs/agent.jsonl` rotates automatically via `LOG_MAX_BYTES` and
  `LOG_BACKUP_COUNT`.
- Evidence is cleaned by `EVIDENCE_TTL_SECONDS` and `EVIDENCE_MAX_BYTES`;
  files newer than one hour are protected from cleanup.
- `data/run/processes.json` is a persistent process-group registry; startup and
  shutdown clean it. If the file is stale after a crash, restart the service.

### Endpoint URL change

1. Deploy the new endpoint and verify `/healthz` + challenge echo.
2. Re-register with `POST /api/fighters/endpoint` using the same
   `fighter_id` / `claim_code` (if the platform allows an update).
3. Keep the old endpoint alive until the platform confirms the switch.
4. Do not change the URL mid-match unless the platform explicitly supports it.

## 7. Post-event

1. Export `data/memory.db` and evidence for review.
2. Preserve logs for the required retention period.
3. Hash/redact flags before sharing.
4. Stop the endpoint or rotate secrets.
5. Archive the final `tools.yaml`, `.env` variable names (not values), and
   model/prompt versions.

## 8. Rollback

- Keep the previous release and `data/` backup.
- If a release fails the contract smoke or security checks, stop it, restore the
  previous release, and replay the smoke test.
- Never roll back `memory.db` across incompatible schema versions without a
  migration test.