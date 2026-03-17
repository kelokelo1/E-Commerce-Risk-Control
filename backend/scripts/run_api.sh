#!/usr/bin/env bash
# 启动后端 API 服务（前台运行）。Ctrl+C 停止。
#
# 关于 worker 数（APP_WORKERS）：
#   决策流水线的单请求成本主要是 CPU（特征编排、SQLAlchemy ORM、Redis pipeline 构造），
#   受 GIL 限制，单进程实测约 17 事件/秒。多进程可以线性摊开这部分 CPU：
#     1 worker  -> 17.5 事件/秒，p95 4.8s
#     6 workers -> 41.8 事件/秒，p95 3.6s（本机 12 逻辑核，已接近上限）
#   注意：每个 worker 都会启动自己的 Outbox 投递与后台清扫任务。
#   这些任务本身是幂等且带锁的（SELECT ... FOR UPDATE SKIP LOCKED、Kafka 消费组），
#   因此多 worker 不会重复执行，但会带来少量冗余调度。演示场景默认单 worker。
set -euo pipefail
cd "$(dirname "$0")/.."
PY="./.venv/Scripts/python.exe"
if [ ! -f "$PY" ]; then
  echo "未找到虚拟环境，请先执行: python -m venv .venv && ./.venv/Scripts/python.exe -m pip install -r requirements.txt" >&2
  exit 1
fi
WORKERS="${APP_WORKERS:-1}"
exec "$PY" -m uvicorn app.main:app \
  --host "${APP_HOST:-0.0.0.0}" \
  --port "${APP_PORT:-8000}" \
  --workers "$WORKERS" \
  --log-level info
