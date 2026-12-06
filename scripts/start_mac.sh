#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
echo "启动 LOL 海克斯大乱斗实时助手（Mac 调试模式）..."
echo "浏览器访问：http://127.0.0.1:8765"
.venv/bin/lol-helper --host 127.0.0.1 --port 8765
