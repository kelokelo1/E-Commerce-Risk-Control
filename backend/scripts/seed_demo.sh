#!/usr/bin/env bash
# 生成（或重置）演示数据
set -euo pipefail
cd "$(dirname "$0")/.."
./.venv/Scripts/python.exe -m scripts.init_db
./.venv/Scripts/python.exe -m scripts.seed_demo "$@"
./.venv/Scripts/python.exe -m scripts.train_and_publish
