#!/usr/bin/env bash
# Start the local API and Vite UI together for development or Mini staging.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON_BIN:-$PROJECT_ROOT/.venv/bin/python}"
FRONTEND_DIR="$PROJECT_ROOT/frontend"
API_HOST="127.0.0.1"
API_PORT="${API_PORT:-8000}"
FRONTEND_HOST="127.0.0.1"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
API_PID=""
API_LOG="${TMPDIR:-/tmp}/forming-grinder-guide-api-$$.log"
ENV_FILE="$PROJECT_ROOT/.env"

cleanup() {
    if [[ -n "$API_PID" ]] && kill -0 "$API_PID" 2>/dev/null; then
        kill "$API_PID" 2>/dev/null || true
        wait "$API_PID" 2>/dev/null || true
    fi
    rm -f "$API_LOG"
}

fail() {
    echo "启动失败：$1" >&2
    exit 1
}

port_is_listening() {
    local port="$1"
    if command -v lsof >/dev/null 2>&1; then
        lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1
        return $?
    fi
    if command -v ss >/dev/null 2>&1; then
        ss -ltn "( sport = :$port )" 2>/dev/null | grep -q ":$port"
        return $?
    fi
    if command -v nc >/dev/null 2>&1; then
        nc -z -w 1 "$API_HOST" "$port" >/dev/null 2>&1
        return $?
    fi
    "$PYTHON" -c 'import socket, sys; s = socket.socket(); s.settimeout(0.5); rc = s.connect_ex((sys.argv[1], int(sys.argv[2]))); s.close(); sys.exit(0 if rc == 0 else 1)' "$API_HOST" "$port" >/dev/null 2>&1
}

api_is_healthy() {
    local body
    body="$(curl --fail --silent --max-time 2 "http://${API_HOST}:${API_PORT}/api/health" 2>/dev/null || true)"
    [[ "$body" == *'"status":"ok"'* || "$body" == *'"status": "ok"'* ]]
}

trap cleanup EXIT INT TERM

[[ -x "$PYTHON" ]] || fail "未找到可用的 Python 3.10+ 解释器（当前 PYTHON=${PYTHON}）。请先在项目根目录执行：python3.11 -m venv .venv，或通过 PYTHON_BIN 指定路径。"
if [[ -f "$ENV_FILE" ]]; then
    set -a
    . "$ENV_FILE"
    set +a
fi
"$PYTHON" -c "import fastapi, uvicorn" 2>/dev/null || fail "缺少 Python 依赖。请执行：\"$PYTHON\" -m pip install -r requirements.txt"
command -v npm >/dev/null 2>&1 || fail "未找到 npm。请先安装 Node.js。"
[[ -x "$FRONTEND_DIR/node_modules/.bin/vite" ]] || fail "未安装前端依赖。请执行：cd frontend && npm ci"

if port_is_listening "$FRONTEND_PORT"; then
    fail "端口 ${FRONTEND_PORT} 已被占用。请关闭已有前端服务后再启动。"
fi

if port_is_listening "$API_PORT" && ! api_is_healthy; then
    echo "端口 ${API_PORT} 已被其他服务占用，正在自动查找可用端口..."
    found_port=""
    for candidate in $(seq $((API_PORT + 1)) $((API_PORT + 20))); do
        if ! port_is_listening "$candidate"; then
            found_port="$candidate"
            break
        fi
    done
    [[ -n "$found_port" ]] || fail "未找到可用的 API 端口（${API_PORT}-$((API_PORT + 20)) 均被占用）。"
    API_PORT="$found_port"
fi

if port_is_listening "$API_PORT"; then
    echo "检测到已有本项目 API，复用 http://${API_HOST}:${API_PORT}。"
else
    "$PYTHON" -m uvicorn src.web_api:app --host "$API_HOST" --port "$API_PORT" >"$API_LOG" 2>&1 &
    API_PID="$!"
    for _ in {1..20}; do
        if api_is_healthy; then
            break
        fi
        sleep 0.25
    done
    api_is_healthy || {
        [[ -f "$API_LOG" ]] && cat "$API_LOG" >&2
        fail "API 未能启动。"
    }
fi

export CAD_API_PROXY_TARGET="http://${API_HOST}:${API_PORT}"
echo "导轨生成器已启动：http://${FRONTEND_HOST}:${FRONTEND_PORT}（API: ${CAD_API_PROXY_TARGET}）"
echo "按 Ctrl+C 将停止本次启动的服务。"
cd "$FRONTEND_DIR"
npm run dev -- --host "$FRONTEND_HOST" --port "$FRONTEND_PORT" --strictPort
