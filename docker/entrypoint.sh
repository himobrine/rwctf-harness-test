#!/usr/bin/env bash
set -euo pipefail

ROOT=/app

# Hosted harness: the platform injects the attempt API and token, so the
# container must drive the attempt itself instead of waiting for calls.
# Precedence: MODE env > explicit command arg (other than "endpoint") >
# BENCHMARK_*/ARENA_SOLVER_* presence > command arg > endpoint.
HOSTED_ENV="${BENCHMARK_TOKEN:-}${BENCHMARK_BASE_URL:-}${ARENA_SOLVER_TOKEN:-}${ARENA_SOLVER_BASE_URL:-}"
if [[ -n "${MODE:-}" ]]; then
    MODE="$MODE"
elif [[ -n "${1:-}" && "$1" != "endpoint" ]]; then
    MODE="$1"
elif [[ -n "$HOSTED_ENV" ]]; then
    MODE=solver
else
    MODE="${1:-endpoint}"
fi
PORT="${PORT:-8000}"
DATA_DIR="${DATA_DIR:-/app/data}"
export PORT DATA_DIR
export TOOLS_CONFIG="${TOOLS_CONFIG:-/app/tools.full.yaml}"
export HOME="${HOME:-/app/data/home}"
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-/app/data/cache}"

mkdir -p \
    "$DATA_DIR" \
    "$DATA_DIR/home" \
    "$DATA_DIR/cache" \
    "$DATA_DIR/evidence" \
    "$DATA_DIR/workspaces" \
    "$DATA_DIR/logs" \
    "$DATA_DIR/run" \
    "$DATA_DIR/attachments" 2>/dev/null || true

agent_pid=""
wg_started=0

cleanup() {
    local code=$?
    trap - EXIT INT TERM
    if [[ -n "$agent_pid" ]]; then
        kill "$agent_pid" 2>/dev/null || true
        wait "$agent_pid" 2>/dev/null || true
    fi
    if [[ "$wg_started" == "1" ]]; then
        wg-quick down "${WG_INTERFACE:-arena}" 2>/dev/null || true
    fi
    exit "$code"
}
trap cleanup EXIT INT TERM

wait_for_agent() {
    for _ in $(seq 1 40); do
        if python3 "$ROOT/docker/healthcheck.py" >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

echo "harness mode: $MODE"

case "$MODE" in
    endpoint)
        exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
        ;;
    solver)
        SOLVER_BASE_URL="${ARENA_SOLVER_BASE_URL:-${BENCHMARK_BASE_URL:-}}"
        SOLVER_TOKEN="${ARENA_SOLVER_TOKEN:-${BENCHMARK_TOKEN:-}}"
        : "${SOLVER_BASE_URL:?BENCHMARK_BASE_URL or ARENA_SOLVER_BASE_URL is required in solver mode}"
        if [[ -z "$SOLVER_TOKEN" && -z "${ARENA_TOKEN_FILE:-}" ]]; then
            echo "BENCHMARK_TOKEN, ARENA_SOLVER_TOKEN or ARENA_TOKEN_FILE is required in solver mode" >&2
            exit 2
        fi

        if [[ -n "${WG_CONFIG:-}" && -f "${WG_CONFIG}" ]]; then
            if [[ "$(id -u)" == "0" ]]; then
                wg-quick up "$WG_CONFIG"
                wg_started=1
            else
                echo "WG_CONFIG is set but the container is not root; use SOCKS5 or a host VPN" >&2
            fi
        fi

        if [[ -z "${LOCAL_AGENT_TOKEN:-}" && "${AUTH_MODE:-none}" != "none" ]]; then
            export LOCAL_AGENT_TOKEN="${PLATFORM_SHARED_SECRET:-}"
        fi

        # Expose the attempt coordinates to the local agent too, so model
        # auto-discovery can use the same sidecar/token.
        export BENCHMARK_BASE_URL="${BENCHMARK_BASE_URL:-$SOLVER_BASE_URL}"
        export ARENA_SOLVER_BASE_URL="$SOLVER_BASE_URL"
        if [[ -n "$SOLVER_TOKEN" ]]; then
            export BENCHMARK_TOKEN="${BENCHMARK_TOKEN:-$SOLVER_TOKEN}"
            export ARENA_SOLVER_TOKEN="$SOLVER_TOKEN"
        fi

        python3 -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" &
        agent_pid=$!
        if ! wait_for_agent; then
            echo "local endpoint failed to become healthy" >&2
            exit 2
        fi

        echo "arena api: $SOLVER_BASE_URL"

        # Keep the token out of argv (visible in ps); the solver reads it from env.
        solver_args=(
            --base-url "$SOLVER_BASE_URL"
            --local-agent "http://127.0.0.1:${PORT}"
            --data-dir "$DATA_DIR"
            --max-turns "${MAX_TURNS:-0}"
            --max-seconds "${MAX_RUN_SECONDS:-21000}"
            --min-challenge-seconds "${MIN_CHALLENGE_SECONDS:-600}"
        )
        [[ -n "${MAX_CHALLENGE_SECONDS:-}" ]] && solver_args+=(--max-challenge-seconds "$MAX_CHALLENGE_SECONDS")
        [[ -n "${TURN_DEADLINE_MS:-}" ]] && solver_args+=(--deadline-ms "$TURN_DEADLINE_MS")
        [[ -n "${ARENA_TOKEN_FILE:-}" ]] && solver_args+=(--token-file "$ARENA_TOKEN_FILE")
        [[ -n "${ARENA_PROXY:-}" ]] && solver_args+=(--proxy "$ARENA_PROXY")
        [[ -n "${ARENA_POC_DIR:-}" ]] && solver_args+=(--poc-dir "$ARENA_POC_DIR")
        [[ -n "${LOCAL_AGENT_TOKEN:-}" ]] && solver_args+=(--local-token "$LOCAL_AGENT_TOKEN")
        [[ "${KEEP_ENV:-0}" == "1" ]] && solver_args+=(--keep-env)
        [[ "${NO_FINISH:-0}" == "1" ]] && solver_args+=(--no-finish)
        [[ "${SHOW_HELP:-0}" == "1" ]] && solver_args+=(--show-help)

        python3 scripts/arena_solver.py "${solver_args[@]}"
        ;;
    shell)
        exec /bin/bash
        ;;
    check)
        set +e
        echo "python: $(python3 --version 2>&1)"
        python3 - <<'PY'
import importlib
for name in ("pwn", "z3", "capstone", "unicorn", "Crypto", "scapy"):
    try:
        importlib.import_module(name)
        print(f"{name}: ok")
    except Exception as exc:
        print(f"{name}: FAILED {exc}")
PY
        for command in nmap gdb gdb-multiarch sqlmap ffuf gobuster nuclei \
                       radare2 rabin2 r2 checksec ruby node npm john hashcat \
                       binwalk foremost exiftool steghide seccomp-tools one_gadget \
                       zsteg file strings objdump readelf; do
            if command -v "$command" >/dev/null 2>&1; then
                echo "$command: $(command -v "$command")"
            else
                echo "$command: MISSING"
            fi
        done
        exit 0
        ;;
    *)
        echo "unknown MODE: $MODE (expected endpoint, solver, shell, check)" >&2
        exit 2
        ;;
esac