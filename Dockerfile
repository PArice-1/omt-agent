FROM ghcr.io/astral-sh/uv:0.13.7 AS uv

# 前端只作为构建阶段
FROM node:22-bookworm-slim AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

# 唯一运行镜像：backend、evals 和 Next.js 共用文件系统，Python 依赖仍各自锁定。
FROM python:3.12-slim-bookworm AS runtime
ARG OMT_EVALS_UID=10001
ARG OMT_EVALS_GID=10001
RUN apt-get update \
    && apt-get install -y --no-install-recommends bash ca-certificates curl git libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=frontend-build /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend-build /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
ENV UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NEXT_TELEMETRY_DISABLED=1
WORKDIR /app/backend
COPY --chown=${OMT_EVALS_UID}:${OMT_EVALS_GID} backend/ ./
RUN uv sync --frozen --no-editable --python /usr/local/bin/python
WORKDIR /app/evals
COPY --chown=${OMT_EVALS_UID}:${OMT_EVALS_GID} evals/ ./
RUN uv sync --frozen --no-install-project --python /usr/local/bin/python
COPY --from=frontend-build --chown=${OMT_EVALS_UID}:${OMT_EVALS_GID} /app/frontend /app/frontend
COPY --chown=${OMT_EVALS_UID}:${OMT_EVALS_GID} scripts/ /app/scripts/
COPY --chown=${OMT_EVALS_UID}:${OMT_EVALS_GID} tests/ /app/tests/
COPY --chown=${OMT_EVALS_UID}:${OMT_EVALS_GID} README.md compose.yaml /app/
RUN if ! getent group "$OMT_EVALS_GID" >/dev/null; then groupadd --gid "$OMT_EVALS_GID" omt; fi \
    && useradd --non-unique --uid "$OMT_EVALS_UID" --gid "$OMT_EVALS_GID" \
       --home-dir /sandbox/home --shell /bin/bash omt \
    && install -d -m 0700 -o "$OMT_EVALS_UID" -g "$OMT_EVALS_GID" /sandbox/home /sandbox/home/.omt \
    && install -d -m 0755 -o "$OMT_EVALS_UID" -g "$OMT_EVALS_GID" /sandbox/workspace /app/evals/tasks /app/evals/output \
    && chown "$OMT_EVALS_UID:$OMT_EVALS_GID" /app /app/backend /app/evals
# 源码在 COPY 时赋权；不对已安装的依赖递归 chown，避免复制整个 node_modules/venv 层。
ENV HOME=/sandbox/home \
    PATH="/app/backend/.venv/bin:${PATH}"
# API 和评测都从此目录执行，evals 可直接检查 Agent 写下的文件；不是任务级隔离沙箱。
WORKDIR /sandbox/workspace
USER omt
CMD ["python", "/app/scripts/evals/container.py", "serve"]
