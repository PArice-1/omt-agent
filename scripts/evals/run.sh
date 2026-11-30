#!/usr/bin/env bash
set -euo pipefail

# 开始真实评测，可能产生模型费用及工具副作用；与 Agent 共用工作目录。
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
command -v python3 >/dev/null 2>&1 || { printf '错误：需要宿主机 python3。\n' >&2; exit 1; }
exec python3 "$ROOT/scripts/evals/runner.py" run "$@"
