#!/usr/bin/env bash
# 部署 / 重启 webapp。在飞牛 NAS 上以 zht 用户运行。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENTRY="$ROOT/backend/server.py"
PID="$(pgrep -f "^/usr/bin/python3 $ENTRY" | head -1 || true)"

if [ -n "${PID:-}" ]; then
  echo "停止旧进程 PID=$PID"
  kill "$PID"
  for _ in $(seq 1 20); do
    pgrep -f "^/usr/bin/python3 $ENTRY" >/dev/null || break
    sleep 0.5
  done
fi

echo "启动服务（项目根目录：$ROOT）"
# systemd (Restart=always) 会自动拉起；若未使用 systemd，可手动后台启动：
if command -v systemctl >/dev/null 2>&1 && systemctl is-enabled fn-webapp.service >/dev/null 2>&1; then
  echo "检测到 systemd 服务，等待自动拉起…"
  sleep 3
else
  cd "$ROOT"
  nohup /usr/bin/python3 "$ENTRY" >>"$ROOT/logs/manual.log" 2>&1 &
fi

curl -fsS -o /dev/null -w '健康检查 HTTP %{http_code}\n' http://127.0.0.1:8080/
