#!/bin/bash
# sql-query 主入口：./main.sh start|stop|restart|status（与 deepq 项目用法一致）
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/run-web.sh" "$@"
