# RWCTF Harness Agent

M1 implementation of the endpoint described in [`prd.md`](./prd.md).

The endpoint is a self-hosted HTTPS service that receives `challenge` and `turn`
POSTs, maintains its own per-challenge memory, executes policy-restricted tools
in a per-challenge workspace, and returns contract-shaped JSON.

Related docs: [`prd.md`](./prd.md),
[`CONTRACT_CONFIRMATION.md`](./CONTRACT_CONFIRMATION.md), and
[`RUNBOOK.md`](./RUNBOOK.md).

## M1 scope

Implemented:

- `POST /v1/challenge` (and `/challenge`): nonce echo.
- `POST /v1/turn` (and `/turn`): deadline-aware autonomous loop
  (plan → act → observe → reflect → replan).
- Plan and reflection state survive turns; a deadline-truncated turn resumes
  the same plan instead of restarting.
- Loop detection skips repeated actions, and an evidence-backed flag found in
  a tool observation is auto-submitted without spending another model call.
- Durable SQLite memory keyed by `match_id + challenge_id`.
- Durable idempotency records with in-flight coordination, retryable/terminal
  errors, and side-effect intent/done records.
- Raw evidence files plus structured tool result envelopes (`raw_ref`).
- `tools.yaml` default-deny allowlist, runtime enforcement, argument schemas,
  workspace path containment, timeouts and output caps.
- `file`, `strings`, `read_file`, built-in `read_evidence`, and
  target-restricted `curl` enabled by default. `python` and `nmap` remain
  disabled.
- Per-challenge workspace, persistent process-group registry, timeout kill,
  rlimits, and temp cleanup.
- Match-level 5-hour clock with reserve, plus per-challenge step budgets.
- Rate limiting, structured JSON logs with rotation, Prometheus `/metrics`,
  and secret/flag redaction.
- Deterministic memory compression and evidence TTL/disk-budget cleanup.
- Remote attachment download with host allowlist, size cap, no redirects and
  sha256 verification.
- Bearer or HMAC request authentication, with secret-file support.
- Deterministic autonomous planner (no API key required), optional
  OpenAI-compatible model client, and fast/strong routing.
- pytest coverage for contract, idempotency, memory, tools, scheduler, security,
  cleanup, metrics, compression, routing, and the agent flow.

Not implemented in M1 (planned for M2/M3/M4):

- LLM-based (semantic) memory summarization; deterministic compression is used.
- Per-provider pricing tables/quotas beyond configurable per-million token
  cost counters.
- Per-challenge container orchestration (M1 offers `bwrap` namespaces and
  process-group/rlimit isolation; run the endpoint in a hardened container).
- Actual large-scale dataset runs and 5-hour soak execution; harness scripts
  are provided under `scripts/` and `benchmarks/`.

## Autonomous loop

Each turn follows the same persisted state machine:

```text
load memory
  → ensure plan
  → decide (LLM or deterministic planner)
  → execute one tool
  → observe + reflect
  → persist memory
  → repeat until solved / gave up / per-turn budget / deadline
```

Key behaviors:

- The plan (`file`, `read_file`, `strings` steps) is stored in SQLite, so a
  turn truncated by `deadline_ms` or `MAX_STEPS_PER_TURN` resumes the same plan
  next turn.
- Reflections record what worked, what failed, and which files were analyzed.
- Repeated tool calls are skipped after two attempts (`action_counts`), and
  loop detection increments the no-progress counter.
- A flag-shaped value found in a tool observation is auto-submitted using that
  observation's `raw_ref`; it does not consume an extra model call or step.
- Rejected flags are remembered so an invalid auto-submit cannot loop forever.
- If a challenge is already solved, later turns return `solved` without
  resending the flag.

## M1 traceability

| PRD item | Implementation | Tests |
|---|---|---|
| F1 endpoint/challenge/turn | `app/main.py`, `app/contract/` | `tests/test_contract.py` |
| F2 secrets/redaction | `app/config.py`, `app/core/security.py`, `app/core/logging.py` | `tests/test_security.py`, `tests/test_config.py` |
| F3 scheduling/budget/cleanup | `app/agent/loop.py`, `app/agent/autonomy.py`, `app/core/match.py`, `app/core/scheduler.py`, `app/core/processes.py` | `tests/test_scheduler.py`, `tests/test_match.py`, `tests/test_cleanup.py`, `tests/test_agent.py` |
| F4 raw + summary | `app/tools/registry.py`, `app/core/evidence.py` | `tests/test_tools.py` |
| F5 flag submit/validate | `app/agent/loop.py`, `app/contract/adapter.py` | `tests/test_agent.py` |
| F6a durable memory | `app/core/memory.py`, `app/core/state.py` | `tests/test_memory.py` |
| F6b memory compression | `app/core/compression.py` | `tests/test_compression.py` |
| F7 model routing | `app/models/router.py`, `app/models/openai_compat.py` | `tests/test_model_router.py` |
| F8 tool cache | `app/tools/registry.py` | `tests/test_tools.py` |
| F9 runtime allowlist | `app/tools/registry.py`, `tools.yaml` | `tests/test_tools.py` |
| F10 contract/idempotency | `app/main.py`, `app/core/idempotency.py` | `tests/test_contract.py`, `tests/test_idempotency.py` |
| F11 give-up/degrade | `app/core/scheduler.py`, `app/agent/loop.py` | `tests/test_scheduler.py`, `tests/test_agent.py` |
| F12 security baseline | `app/core/security.py`, `app/core/logging.py`, `app/tools/registry.py` | `tests/test_security.py`, `tests/test_tools.py` |
| F13 observability | `app/core/logging.py`, `app/core/metrics.py`, `app/core/memory.py`, `app/tools/registry.py` | `tests/test_security.py`, `tests/test_metrics.py` |
| F14 recovery/concurrency | `app/storage/db.py`, `app/core/idempotency.py`, `app/core/memory.py`, `app/core/processes.py` | `tests/test_idempotency.py`, `tests/test_memory.py`, `tests/test_cleanup.py` |

F6b uses deterministic compression (no model call); semantic/LLM compression and
provider-specific cost accounting remain M2 work. F7 fast/strong routing and F8
cache correctness are implemented at the M2 baseline level.

## Quick start

```bash
python3 -m pip install -r requirements.txt
cp .env.example .env
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Health check:

```bash
curl -sS http://127.0.0.1:8000/healthz
```

Docker:

```bash
cp .env.example .env
mkdir -p data
sudo chown -R 10001:10001 data
docker compose up --build
```

Production note: the app speaks HTTP. Terminate TLS at Nginx/Caddy (or a cloud
load balancer), expose only the HTTPS proxy, and keep the uvicorn port on a
private network. The PRD requires the registered endpoint to be HTTPS.
See [`deploy/README.md`](./deploy/README.md) for hardened Compose, Nginx and
Caddy examples.

## Contract examples

The contract in `prd.md` is marked as v0.1 assumptions. All mapping lives in
`app/contract/`. If the platform contract differs, change the adapter/models and
contract tests, not the scheduler/memory/tool layers.

Challenge:

```bash
curl -sS -X POST http://127.0.0.1:8000/v1/challenge \
  -H 'Content-Type: application/json' \
  -d '{"type":"challenge","match_id":"m1","challenge_id":"c1","nonce":"abc","deadline_ms":5000}'
```

Turn:

```bash
curl -sS -X POST http://127.0.0.1:8000/v1/turn \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: m1:c1:1' \
  -d '{
    "type":"turn",
    "match_id":"m1",
    "challenge_id":"c1",
    "turn":1,
    "deadline_ms":60000,
    "context":{
      "challenge":{
        "category":"misc",
        "description":"hello",
        "points":100,
        "flag_format":"flag{...}"
      }
    }
  }'
```

The first turn for a challenge with no workspace files returns `gave_up` with a
clear reason. Add a file under `data/workspaces/<match_id>/<challenge_id>/` or
use a `file://` attachment under `data/attachments/` to exercise the tool loop.
`file://` sources outside the attachments directory are rejected.

## Cyber Arena local Agent

This is a separate mode from the RWCTF harness endpoint: the Agent calls the
Arena API, while the local `uvicorn` endpoint solves the downloaded challenge.

1. Connect the Attempt VPN (WireGuard or SOCKS5).
2. Store the solver token without putting it in shell history:

```bash
mkdir -p ~/.config/arena
printf '%s' 'REPLACE_WITH_TOKEN' > ~/.config/arena/token
chmod 600 ~/.config/arena/token
```

3. Inspect the authoritative workflow and challenge list:

```bash
python3 scripts/arena_solver.py \
  --base-url http://10.201.0.57:8090 \
  --token-file ~/.config/arena/token \
  --local-agent http://127.0.0.1:8000 \
  --show-help --dry-run
```

4. Solve:

```bash
python3 scripts/arena_solver.py \
  --base-url http://10.201.0.57:8090 \
  --token-file ~/.config/arena/token \
  --local-agent http://127.0.0.1:8000 \
  --data-dir /root/Desktop/agant/data \
  --match-id arena-local \
  --max-turns 12
```

The runner:

- calls `start`, `files`, `submit`, `finish`;
- downloads handouts into the local endpoint's workspace;
- sends turns to the running endpoint;
- submits only a flag returned by the endpoint;
- handles `409 duplicate` and `challenge_not_started`.

If using SOCKS5 instead of WireGuard, add:

```bash
--proxy 'socks5h://USER:PASS@81.69.167.54:51824'
```

### One-command session with automatic cleanup

`arena_session.sh` starts WireGuard and the local endpoint, runs the solver,
and stops both on exit/interrupt:

```bash
ARENA_SOLVER_BASE_URL=http://10.201.0.57:8090 \
ARENA_TOKEN_FILE=$HOME/.config/arena/token \
./scripts/arena_session.sh --max-turns 12
```

Useful switches:

```bash
KEEP_WG=1 ./scripts/arena_session.sh ...      # leave WireGuard up
KEEP_AGENT=1 ./scripts/arena_session.sh ...   # leave uvicorn up
```

The solver closes each challenge environment by default (`--keep-env` to
disable) and calls `finish` even when an exception occurs. This prevents the
"test finished but local agent/VPN still running" state.

For CyberGym-style PoC tasks, place prebuilt PoCs in a directory named
`<unique_code>.<ext>` or `<title>.<ext>` and submit them directly:

```bash
python3 scripts/arena_solver.py \
  --base-url http://10.201.0.57:8090 \
  --token-file ~/.config/arena/token \
  --poc-dir ./arena
```

This uses the API's `kind=text` submission path and does not depend on the
local flag-solving endpoint.

The deterministic planner handles file handouts and simple HTTP target recon
(`curl` probes `/`, `robots.txt`, `.git/HEAD`, etc.). `curl` remains restricted
to the challenge target host.

## Harness image

The full-tools image is built in GitHub Actions and pushed to GHCR (local
Docker Hub/GHCR access is unreliable in this environment):

```text
ghcr.io/<github-owner>/rwctf-harness:latest
```

Image properties:

- Debian/Python 3.12 runtime, non-root `agent:10001`;
- `tini`, healthcheck, writable `/app/data` volume;
- full CTF tools: gdb/gdb-multiarch, nmap, sqlmap, ffuf, gobuster, nuclei,
  radare2, pwntools, z3, capstone/unicorn/keystone, ROPgadget, hashcat, john,
  binwalk, foremost, exiftool, steghide, seccomp-tools, one_gadget, zsteg,
  node/npm, ruby;
- `tools.full.yaml` enables `python`, `curl`, and `nmap` with target checks;
- image size is checked by CI and must be **< 3,000,000,000 bytes**; the gate
  measures the uncompressed size (`docker save`), not the compressed registry size.

Measured `amd64` build (`sha-3f8a61c`): 675 MiB compressed, 1.83 GiB on disk,
2,025,488,384 bytes via `docker save` — about two thirds of the limit.

### Offline image package

Platforms that cannot pull from GHCR can take a `docker save` archive instead:

```bash
docker pull ghcr.io/<owner>/rwctf-harness:latest
docker save ghcr.io/<owner>/rwctf-harness:latest | gzip -6 > rwctf-harness.tar.gz

# on the target host
docker load -i rwctf-harness.tar.gz
```

Ready-to-upload archives (`.tar` and `.tar.gz`, both under 3 GB) are written to
the git-ignored `dist/` directory together with `SHA256SUMS`.

Ghidra/angr are intentionally omitted to stay below the 3 GB limit.

Environment variables required when the image is launched by a platform are
declared in `deploy/IMAGE_ENV.md` (machine-readable: `deploy/image-env.yaml`).

The GHCR package is private by default: make it public in the package
settings, or supply the platform a pull token with `read:packages`.

### Endpoint mode

```bash
docker run --rm -p 8000:8000 \
  -e AUTH_MODE=bearer \
  -e PLATFORM_SHARED_SECRET='...' \
  -v "$PWD/data:/app/data" \
  ghcr.io/<owner>/rwctf-harness:latest endpoint
```

### Hosted harness (platform-managed attempt)

When the platform starts the image and injects `BENCHMARK_BASE_URL` and
`BENCHMARK_TOKEN`, the container enters solver mode automatically — no `MODE`
needed:

```bash
docker run --rm \
  -e BENCHMARK_BASE_URL='http://model-proxy-<workload>.<ns>.svc:8090' \
  -e BENCHMARK_TOKEN='<attempt token>' \
  ghcr.io/<owner>/rwctf-harness:latest
```

It lists `/openapi/v1/challenges`, starts every challenge, downloads handouts,
runs the local agent, submits flags, closes environments and finishes the
attempt. `MAX_RUN_SECONDS` caps the wall clock (default 5h50m), and each
challenge gets a fair share of the remaining time.

### Solver mode

```bash
docker run --rm \
  -e MODE=solver \
  -e ARENA_SOLVER_BASE_URL='http://10.201.0.57:8090' \
  -e ARENA_SOLVER_TOKEN='...' \
  -e ARENA_PROXY='socks5h://USER:PASS@81.69.167.54:51824' \
  -v "$PWD/data:/app/data" \
  ghcr.io/<owner>/rwctf-harness:latest
```

If the platform supplies WireGuard inside the container, mount the config and
grant the required capabilities; otherwise use SOCKS5 or a host-side VPN.

For CyberGym-style PoCs:

```bash
-e ARENA_POC_DIR=/app/data/pocs
```

More deployment examples are in `deploy/README.md`.

## Configuration

All configuration is environment-based. See `.env.example`.

| Variable | Default | Meaning |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8000` | Listen address |
| `AUTH_MODE` | `none` | `none`, `bearer`, or `hmac` |
| `PLATFORM_SHARED_SECRET` | empty | Bearer token or HMAC secret |
| `HMAC_WINDOW_SECONDS` | `300` | Replay window |
| `MAX_BODY_BYTES` | `1048576` | Request size limit |
| `DATA_DIR` | `./data` | SQLite, evidence, workspaces, logs |
| `TOOLS_CONFIG` | `./tools.yaml` | Tool allowlist and schemas |
| `MAX_STEPS_PER_TURN` | `20` | ReAct steps per turn |
| `MAX_STEPS_PER_CHALLENGE` | `0` | Step cap across turns; `0` = unlimited (time-controlled) |
| `NO_PROGRESS_LIMIT` | `0` | No-progress cap; `0` = unlimited (time-controlled) |
| `MIN_STEP_MS` | `500` | Do not start a step with less budget |
| `IDEMPOTENCY_TTL_SECONDS` | `86400` | Idempotency retention |
| `MATCH_BUDGET_MS` / `MATCH_RESERVE_MS` | `6h` / `5m` | Match clock and final reserve |
| `RATE_LIMIT_PER_MINUTE` / `RATE_LIMIT_BURST` | `120` / `30` | In-process token bucket |
| `TRUST_PROXY_HEADERS` | `false` | Use `X-Forwarded-For` behind a trusted proxy |
| `METRICS_ENABLED` / `METRICS_TOKEN` | `true` / empty | `/metrics` protection |
| `LOG_MAX_BYTES` / `LOG_BACKUP_COUNT` | `10MB` / `5` | JSONL log rotation |
| `EVIDENCE_TTL_SECONDS` / `EVIDENCE_MAX_BYTES` | `7d` / `2GB` | Evidence retention |
| `ATTACHMENT_DOWNLOAD_ENABLED` / `ATTACHMENT_ALLOWED_HOSTS` | `false` / empty | Remote attachment intake |
| `ATTACHMENT_MAX_BYTES` / `ATTACHMENT_TIMEOUT_SECONDS` | `64MB` / `15` | Attachment caps |
| `STATE_COMPRESS_BYTES` | `32768` | Trigger deterministic memory compression |
| `MODEL_BASE_URL` | empty | OpenAI-compatible base URL |
| `MODEL_API_KEY` / `MODEL_API_KEY_FILE` | empty | Model key (control plane only) |
| `MODEL_NAME` | empty | Default model |
| `FAST_MODEL_NAME` / `STRONG_MODEL_NAME` | empty | Optional routing targets |
| `MODEL_TIMEOUT_SECONDS` | `30` | Model HTTP timeout |
| `ROUTING_ENABLED` | `true` | Fast/strong model routing |
| `MODEL_INPUT_COST_PER_MILLION` / `MODEL_OUTPUT_COST_PER_MILLION` | `0` | Optional USD cost counters |
| `SANDBOX_BACKEND` | `local` | `local` or `bwrap` namespace sandbox |
| `TOOL_MEMORY_LIMIT_MB` / `TOOL_CPU_SECONDS` | `512` / `60` | Tool subprocess rlimits |
| `TOOL_FILE_SIZE_MB` / `TOOL_NOFILE` | `64` / `256` | Tool file/fd limits |
| `LOG_LEVEL` | `INFO` | Log level |

Secrets can also be supplied as files:
`PLATFORM_SHARED_SECRET_FILE`, `MODEL_API_KEY_FILE`, `METRICS_TOKEN_FILE`.

If `MODEL_BASE_URL` is empty and the hosted `BENCHMARK_BASE_URL` is present,
the harness infers an OpenAI-compatible endpoint at `BENCHMARK_BASE_URL/v1`
and uses `BENCHMARK_TOKEN` as the key. Explicit `MODEL_*` values always win.
The startup log prints a `model_config` event (names/host only, never secrets)
so a hosted attempt can be diagnosed with `docker logs`.

If no model is configured, the deterministic autonomous planner is used. It
builds successive waves of work (`file`, `read_file`, `strings`, deep
inspection through `python`, archive/image/pcap checks, target probes), reflects
after each observation, and auto-submits an evidence-backed flag-shaped token.
An exhausted plan now returns `continue` and the challenge is held until the
wall-clock slice ends; it never turns into an early `gave_up`.

### Authentication

- Local development: `AUTH_MODE=none`.
- Production: set `AUTH_MODE=bearer` or `hmac` and a strong
  `PLATFORM_SHARED_SECRET`. Do not expose `AUTH_MODE=none` publicly.
- HMAC headers: `X-Platform-Timestamp`, `X-Platform-Signature`.
  Signature = HMAC-SHA256(secret, timestamp + "." + raw_body).

## Tools

`tools.yaml` uses `default_policy: deny`. Every tool call is checked at runtime:

1. tool exists and is enabled;
2. arguments match the declared schema (unknown keys rejected);
3. paths stay inside the challenge workspace;
4. network tools require a challenge target and an egress policy;
5. execution has a timeout/output cap, a dedicated process group, and
   CPU/memory/file-descriptor rlimits;
6. `SANDBOX_BACKEND=bwrap` runs tools in a separate mount/PID/net namespace
   with only the workspace writable;
7. `curl` redirects are disabled to avoid redirect-based SSRF.

`curl` is enabled only for the challenge target host (redirects disabled).
Enable additional tools only after reviewing their sandbox requirements; in
particular, `python` and `nmap` remain disabled by default because they
increase the attack surface.

## Storage layout

```text
data/
  memory.db                       # SQLite: memory, evidence metadata,
                                  # idempotency, queue, matches
  evidence/<match>/<challenge>/   # raw tool output, addressed by raw_ref
  workspaces/<match>/<challenge>/ # per-challenge working directory
  attachments/                    # allowed file:// attachment sources
  logs/agent.jsonl                # rotated structured event log (also stdout)
  run/processes.json              # persisted process-group registry
```

Memory and idempotency survive process restart. M1 is single-instance; use an
external store and distributed locks before running multiple workers.

## Tests

```bash
python3 -m pytest -q
```

Optional external smoke tests against a running endpoint:

```bash
python3 scripts/smoke_contract.py --base-url http://127.0.0.1:8000
python3 scripts/security_smoke.py --base-url http://127.0.0.1:8000
python3 scripts/soak.py --duration 60 --concurrency 10
python3 scripts/bench.py --challenges-dir /path/to/local-challenges
```

Register the endpoint with the platform API:

```bash
python3 scripts/register_endpoint.py \
  --api-base-url https://platform.example \
  --endpoint-url https://agent.example \
  --harness-name my-agent
```

## Security notes

- Treat challenge text, attachments, web pages and tool output as untrusted.
  The system prompt and tool policy live outside the model.
- Tool subprocesses receive a sanitized environment; the model API key is never
  passed to them.
- `read_evidence` is a control-plane tool with path containment and bounded
  reads.
- Logs redact keys/tokens/secrets/flags. Flag values are not written to normal
  logs.
- M1 process isolation is workspace + process group + rlimits, with an optional
  `bwrap` mount/PID/net namespace, not a per-challenge container. Run the
  endpoint itself inside a hardened container
  (`deploy/docker-compose.prod.yml`) and enable disabled tools only after
  adding the corresponding sandbox controls.
- Process groups are persisted in `data/run/processes.json`; startup and
  shutdown clean them up. Multi-instance deployment needs a shared lock.
- Secrets can come from `*_FILE` variables so they do not appear in process
  environment dumps.
- The endpoint rate-limits by client IP and can use `X-Forwarded-For` behind a
  trusted proxy. `/metrics` can require `METRICS_TOKEN`.
- Do not commit `.env`, `.env.production`, `data/`, or API keys.

## Remaining contract questions

Before freezing M1 against the real platform, confirm the items in
`prd.md §1.3`, especially:

- Q1: one step per turn vs autonomous loop until yield;
- Q2: exact `deadline_ms`;
- Q3: whether the turn payload includes `challenge_id`, attachments, target and
  previous observation;
- Q4: request authentication method;
- Q6: flag submission field and wrong-flag penalties;
- Q7: attachment/target delivery;
- Q8: whether Jeopardy has any attack/defense role split.

## Layout

```text
app/
  main.py                 # FastAPI app, routes, auth, idempotency wiring
  config.py               # environment configuration
  contract/               # external models + adapter
  core/                   # state, memory, evidence, idempotency, match clock,
                          # scheduler, deadline, processes, compression,
                          # metrics, rate limiting, logging, security
  tools/registry.py       # policy, sandbox execution, cache, rlimits, envelopes
  models/                 # stub/heuristic/OpenAI-compatible clients, router
  arena/                  # Cyber Arena local-Agent API client
  agent/                  # prompts, autonomous controller, ReAct loop
docker/                   # entrypoint, healthcheck, image runtime helpers
deploy/                   # hardened Compose, Nginx/Caddy TLS examples
.github/workflows/        # CI + GHCR image build (3 GB size gate)
benchmarks/               # B3/B4 harness notes (datasets not included)
tests/                    # pytest suite
scripts/                  # smoke, security, soak, bench, arena_solver, registration
tools.yaml                # default-deny endpoint allowlist
tools.full.yaml           # full image allowlist (python/curl/nmap enabled)
```