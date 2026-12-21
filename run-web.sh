#!/bin/bash
# sql-query web 服务起停脚本：./run-web.sh start|stop|restart|status
# （与 deepq 项目 run-web.sh 用法一致）
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

PORT=8032
HOST="0.0.0.0"
APP="src.web_main:app"
PID_FILE="$DIR/web.pid"
LOG_FILE="$DIR/web.log"

# 优先用项目 .venv，没有则回退系统 python3
if [ -x "$DIR/.venv/bin/python" ]; then
    PYTHON="$DIR/.venv/bin/python"
else
    PYTHON="$(command -v python3)"
fi

status() {
    if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
        PID=$(lsof -nP -t -iTCP:$PORT -sTCP:LISTEN | head -n 1)
        echo "sql-query web service is RUNNING on http://$HOST:$PORT (PID: $PID)"
        return 0
    else
        echo "sql-query web service is STOPPED"
        return 1
    fi
}

stop() {
    echo "Stopping sql-query web service..."
    # 按项目归属杀进程（cwd 判定），防止多次启动导致端口外的残留实例堆积
    for p in $(pgrep -f "uvicorn.*src.web_main" 2>/dev/null || true); do
        cwd=$(lsof -p "$p" 2>/dev/null | awk '$4=="cwd"{print $NF}' | head -1)
        [ "$cwd" = "$DIR" ] && kill -9 "$p" 2>/dev/null || true
    done
    PIDS=$(lsof -nP -t -iTCP:$PORT -sTCP:LISTEN 2>/dev/null || true)
    if [ -n "$PIDS" ]; then
        kill $PIDS 2>/dev/null || true
        sleep 1
        PIDS=$(lsof -nP -t -iTCP:$PORT -sTCP:LISTEN 2>/dev/null || true)
        if [ -n "$PIDS" ]; then
            kill -9 $PIDS 2>/dev/null || true
        fi
    fi
    rm -f "$PID_FILE"
    echo "Stopped."
}

start() {
    if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
        PID=$(lsof -nP -t -iTCP:$PORT -sTCP:LISTEN | head -n 1)
        echo "sql-query web service is already running (PID: $PID)"
        return 0
    fi

    echo "Starting sql-query web service on http://$HOST:$PORT..."
    "$PYTHON" -c "
import subprocess
with open('$LOG_FILE', 'a') as f:
    proc = subprocess.Popen(
        ['$PYTHON', '-m', 'uvicorn', '$APP', '--host', '$HOST', '--port', '$PORT'],
        cwd='$DIR',
        stdin=subprocess.DEVNULL,
        stdout=f,
        stderr=f,
        start_new_session=True,
    )
    with open('$PID_FILE', 'w') as pf:
        pf.write(str(proc.pid))
"
    # 轮询等待端口就绪（应用初始化含向量库加载，可能需数秒），最长 30 秒
    for i in $(seq 1 30); do
        if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
            status
            return 0
        fi
        sleep 1
    done
    echo "WARNING: service not listening on $PORT after 30s, check $LOG_FILE"
    return 1
}

case "$1" in
    start)
        start
        ;;
    stop)
        stop
        ;;
    restart)
        stop
        start
        ;;
    status)
        status
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
