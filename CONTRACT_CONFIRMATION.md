# Harness Contract Confirmation Checklist

Use this one-pager with the organizers before freezing M1. The current
implementation treats the items below as **assumptions** isolated in
`app/contract/`.

## A. Turn execution model

| # | Question | Why it matters | Answer |
|---|---|---|---|
| A1 | Is one turn one action/step, or may the endpoint run its own ReAct loop until it yields? | Decides step machine vs long-running loop | |
| A2 | What is the exact `deadline_ms` value and when does the timer start? | Budgets, watchdog, timeouts | |
| A3 | If the endpoint returns early, will the platform call the same challenge again? | Scheduling and memory | |
| A4 | Can the endpoint switch challenges between turns? | Queue/scheduler design | |

## B. Payload and correlation

| # | Question | Why it matters | Answer |
|---|---|---|---|
| B1 | Does every turn include `challenge_id`? | Memory key and idempotency key | |
| B2 | Are `turn` values global per match or per challenge? | Idempotency collision risk | |
| B3 | Does the payload include attachments, target host/port, and previous observation? | Tool/network design | |
| B4 | What is the exact JSON schema for `challenge` and `turn`? | Adapter correctness | |

## C. Authentication and retries

| # | Question | Why it matters | Answer |
|---|---|---|---|
| C1 | How does the platform authenticate requests (bearer, HMAC, IP allowlist)? | Public endpoint security | |
| C2 | On timeout/5xx, does the platform retry with the same `Idempotency-Key`? | Idempotency state machine | |
| C3 | What status codes / `Retry-After` does the platform understand? | In-flight duplicate handling | |
| C4 | Is there a request body size limit? | Ingress limits | |

## D. Flags and scoring

| # | Question | Why it matters | Answer |
|---|---|---|---|
| D1 | Which response field/endpoint submits a flag? | `TurnResponse.flag` mapping | |
| D2 | Are wrong-flag attempts penalized or rate-limited? | Submit policy | |
| D3 | Is partial credit or multi-flag scoring used? | Scheduler value model | |
| D4 | What is the flag format per category? | Validation | |

## E. Attachments and network

| # | Question | Why it matters | Answer |
|---|---|---|---|
| E1 | Are attachments delivered by URL, pre-mounted, or in the payload? | Download/mount logic | |
| E2 | Is `sha256` provided? | Integrity checks | |
| E3 | Is the challenge target reachable from the endpoint? | Egress allowlist | |
| E4 | Are external internet/搜索/writeups allowed? | Compliance and model prompts | |

## F. Roles and match format

| # | Question | Why it matters | Answer |
|---|---|---|---|
| F1 | In Jeopardy, is `your_role` fixed to `solver`? | Role routing | |
| F2 | Does any attack/defense role split exist? | Strategy symmetry | |
| F3 | Total match duration, challenge count, and scoring rules? | Budgets and targets | |
| F4 | When does the 5-hour window start? | Global scheduler | |

## G. Operations

| # | Question | Why it matters | Answer |
|---|---|---|---|
| G1 | Can the endpoint URL change during the event? | Re-registration | |
| G2 | What is the re-registration procedure? | Runbook | |
| G3 | What logs/traces does the platform retain? | Post-event review | |
| G4 | What data-retention/privacy rules apply? | Evidence/log retention | |
| G5 | Which model providers are whitelisted? | Model routing/compliance | |
| G6 | What fields does `POST /api/enter` require and return? | `scripts/register_endpoint.py` | |
| G7 | Does `POST /api/fighters/endpoint` support updating an existing endpoint? | URL change/rollback | |

## H. Image and runtime

| # | Question | Why it matters | Answer |
|---|---|---|---|
| H1 | Is the deliverable an image, an HTTPS endpoint, or both? | Packaging and registration | |
| H2 | Which registry and pull secret should be used? | GHCR auth/visibility | |
| H3 | Which architecture is required (`amd64`, `arm64`)? | Build platform | |
| H4 | How is the size limit measured (compressed/uncompressed, bytes or GB)? | 3 GB gate in CI | |
| H5 | Is `/app/data` mounted as a writable volume? | Non-root UID 10001, persistence | |
| H6 | Is the challenge network direct, SOCKS5, or WireGuard? Are `NET_ADMIN`/`/dev/net/tun` available? | Solver connectivity | |
| H7 | Is general internet access allowed during a match? | Tool installs, writeups, model APIs | |

## Sign-off

| Item | Owner | Date | Notes |
|---|---|---|---|
| Contract v0.1 reviewed | | | |
| Q1–Q8 confirmed | | | |
| M1 freeze approved | | | |
| Security baseline reviewed | | | |
| Registration fields ready | | | |