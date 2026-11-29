#!/usr/bin/env bash
# Start WireGuard + the local harness endpoint, run the Arena solver, then stop
# both even when the solver fails or you press Ctrl-C.
#
# Usage:
#   ARENA_SOLVER_BASE_URL=http://10.201.0.57:8090 \
#   ARENA_TOKEN_FILE=$HOME/.config/arena/token \
#   ./scripts/arena_session.sh [arena_solver.py args...]
#
# Optional:
#   WG_CONFIG=/etc/wireguard/arena.conf
#   WG_INTERFACE=arena
#   AGENT_PORT=8000
#   DATA_DIR=./data
#   KEEP_WG=1
#   KEEP_AGENT=1

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

: "${ARENA_SOLVER_BASE_URL:?set ARENA_SOLVER_BASE_URL}"
: "${ARENA_TOKEN_FILE:=${HOME}/.config/arena/token}"
: "${WG_CONFIG:=/etc/wireguard/arena.conf}"
: "${WG_INTERFACE:=arena}"
: "${AGENT_HOST:=127.0.0.1}"
: "${AGENT_PORT:=8000}"
: "${DATA_DIR:=${ROOT}/data}"
: "${KEEP_WG:=0}"
: "${KEEP_AGENT:=0}"
: "${AGENT_PID_FILE:=/tmp/opencode/arena-agent.pid}"

mkdir -p /tmp/opencode "$(dirname "$AGENT_PID_FILE")"

agent_pid=""
started_wg=0

cleanup() {
    local code=$?
    trap - EXIT INT TERM
    if [[ "$KEEP_AGENT" != "1" && -n "$agent_pid" ]]; then
        kill "$agent_pid" 2>/dev/null || true
        wait "$agent_pid" 2>/dev/null || true
        rm -f "$AGENT_PID_FILE"
    fi
    if [[ "$KEEP_WG" != "1" && "$started_wg" == "1" ]]; then
        wg-quick down "$WG_INTERFACE" 2>/dev/null || true
    fi
    exit "$code"
}
trap cleanup EXIT INT TERM

if [[ ! -f "$ARENA_TOKEN_FILE" ]]; then
    echo "token file not found: $ARENA_TOKEN_FILE" >&2
    exit 2
fi

if [[ -f "$WG_CONFIG" ]]; then
    if ! wg show "$WG_INTERFACE" >/dev/null 2>&1; then
        echo "bringing up WireGuard $WG_INTERFACE"
        wg-quick up "$WG_CONFIG"
        started_wg=1
    else
        echo "WireGuard $WG_INTERFACE already up"
    fi
else
    echo "WireGuard config not found: $WG_CONFIG (using existing network)" >&2
fi

echo "starting local endpoint on ${AGENT_HOST}:${AGENT_PORT}"
DATA_DIR="$DATA_DIR" python3 -m uvicorn app.main:app \
    --host "$AGENT_HOST" --port "$AGENT_PORT" \
    >/tmp/opencode/arena-agent.log 2>&1 &
agent_pid=$!
echo "$agent_pid" >"$AGENT_PID_FILE"

check_health() {
    python3 -c \
        'import sys, urllib.request; urllib.request.urlopen(sys.argv[1], timeout=1)' \
        "http://${AGENT_HOST}:${AGENT_PORT}/healthz" >/dev/null 2>&1
}

for _ in $(seq 1 30); do
    if check_health; then
        break
    fi
    sleep 0.5
done

if ! check_health; then
    echo "local endpoint failed to become healthy; see /tmp/opencode/arena-agent.log" >&2
    exit 2
fi

local_token_args=()
if [[ -n "${LOCAL_AGENT_TOKEN:-}" ]]; then
    local_token_args+=(--local-token "$LOCAL_AGENT_TOKEN")
fi

python3 scripts/arena_solver.py \
    --base-url "$ARENA_SOLVER_BASE_URL" \
    --token-file "$ARENA_TOKEN_FILE" \
    --local-agent "http://${AGENT_HOST}:${AGENT_PORT}" \
    --data-dir "$DATA_DIR" \
    "${local_token_args[@]}" \
    "$@"