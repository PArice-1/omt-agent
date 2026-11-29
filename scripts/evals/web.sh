#!/usr/bin/env bash
set -euo pipefail

# 启动同一测试容器的 API 和完整前端，供宿主机访问。
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
command -v python3 >/dev/null 2>&1 || { printf '错误：需要宿主机 python3。\n' >&2; exit 1; }
exec python3 "$ROOT/scripts/evals/runner.py" web "$@"
