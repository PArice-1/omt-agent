# OMT

一个基于 **LangChain / LangGraph** 的轻量级 AI Agent 应用，提供终端 TUI、Web 界面和 HTTP API，支持工具调用、持久化会话与可选的本地知识库。

本仓库统一维护后端、前端、知识库插件与评测工具；Python 包名及命令沿用 `omt`、`omt-api` 和 `rag-mcp`。

> 项目仍在开发中，面向**可信本机、单用户**场景。内置工具能够读写文件和执行 Bash，**没有工具沙箱、执行前审批或副作用回滚**。HTTP API 当前无鉴权，请勿向公网或不可信网络开放；模型调用可能产生费用。

## 主要能力

- **终端交互**：Textual 全屏 TUI，支持 Markdown、折叠工具输出、模型和会话选择；也可使用逐行模式。
- **Web 工作台**：基于 Next.js + TypeScript，支持模型配置、SSE 增量聊天、独立 reasoning、工具记录及 token / 上下文用量展示。
- **共用 Agent 核心**：CLI 与 API 共用模型配置、工具组装和 SQLite 会话存储，可继续已完成的历史会话。
- **工具与扩展**：内置 `read`、`write`、`edit`、`bash`，支持 MCP 服务接入与 Skills 发现。
- **可选知识库**：通过 MCP 接入基于 Ollama 向量与本地 Qdrant 的 RAG 插件，不安装插件也能运行后端。
- **评测工作台**：支持 LangSmith 与本地评测，包含 14 题公开 benchmark 基础回归集和三道 Agent 进阶题，通过实际产物与测试验收执行型任务。

## 仓库结构

| 目录 | 职责 |
| --- | --- |
| [backend](backend/README.md) | CLI/TUI、HTTP API、Agent 与会话核心 |
| [frontend](frontend/README.md) | Next.js 本机 Web 界面与同源 API 代理 |
| [knowledge_base](knowledge_base/README.md) | 可独立安装、通过 MCP 接入的知识库 |
| [evals](docs/evals.md) | 任务集、评测执行、评分器与报告 |
| [benchmark](docs/evals-benchmark-integration.md) | 固定版本的公开基准材料与执行适配 |
| [scripts](scripts/) | 安装、启动、插件配置与 Docker 评测入口 |
| [docs](docs/README.md) | 统一文档、接口契约与测试说明 |

## 本机快速开始

需要 **Python 3.12+、uv、Node.js 22.19+、npm 和 Bash**，支持 Linux/macOS。以下命令从仓库根目录执行，安装脚本默认只安装 backend 与 frontend。

```bash
./scripts/setup.sh

# 选择终端或 Web 入口，无需同时启动。
./scripts/start-cli.sh          # 默认全屏 TUI
./scripts/start-cli.sh --plain  # 逐行模式
./scripts/start-web.sh          # API :8000 + Web :3000
```

### 首次配置模型

- **终端**：按 F2 或输入 `/login`，选择厂商、配置凭据并选择模型；Ollama 无需 API Key，但需要自行启动服务并准备模型。
- **Web**：打开 [http://127.0.0.1:3000](http://127.0.0.1:3000)，通过左侧“添加模型”完成配置，再点击右上角“未连接”→“连接本机后端”。

未配置模型也能进入配置界面。普通启动不会自动调用聊天模型；显式登录可能查询厂商模型目录，提交消息才会调用聊天模型并可能执行工具。

### 端口与工作目录

```bash
./scripts/start-web.sh --api-port 8001 --port 3001
./scripts/start-api.sh --port 8001  # 仅启动 API
```

Web 启动脚本管理本次创建的 API/Web 进程组，Ctrl+C 一起退出；端口占用时明确失败，不接管或复用已有服务。API 存活检查为 `/health`，交互文档为 `/docs`；健康检查通过不代表模型已就绪。

CLI/API 保留调用者的工作目录，会话归属与文件/Bash 工具均基于该目录。要操作其他项目，先切换到目标目录，再通过绝对路径调用启动脚本。模型配置及会话数据默认保存在 `~/.omt`，不写入仓库。

完整启动、生产模式与故障处理见 [快速开始](docs/quickstart.md)。

## Docker 测试与评测

需要 Linux Docker Engine、支持 `up --wait` 和可选 `env_file` 的 Docker Compose，以及宿主机 Bash、Python 3.12+；不必在宿主机安装项目 Python/Node 依赖。

根 [Dockerfile](Dockerfile) 与 [compose.yaml](compose.yaml) 构建一个运行镜像、启动一个 `omt` 测试容器，包含 backend、evals 和完整前端，**不包含知识库/RAG 或 Ollama**。

### 仅测试 Web

```bash
./scripts/evals/web.sh --build
```

打开 [http://127.0.0.1:3000](http://127.0.0.1:3000) 并配置模型；宿主机可通过 [http://127.0.0.1:8000](http://127.0.0.1:8000) 访问 API。此流程不要求 LangSmith。

### 本地基础回归

完成模型配置后，可直接执行 14 题基础回归集，无需注册云端 Dataset：

```bash
./scripts/evals/run.sh --local --suite regress \
  --trials 1 --max-concurrency 1 --timeout 900
```

`--local` 直接读取本地题目，不创建 LangSmith 客户端，但**仍会调用真实模型、执行工具并可能计费**，也不关闭后端自身的 tracing。当前题集是 Terminal-Bench、HumanEval+ 与 MBPP+ 的固定子集，不代表官方全量成绩。

### LangSmith 评测

先在本地 `evals/.env` 配置 `LANGSMITH_API_KEY`，不要提交凭据，再执行：

```bash
./scripts/evals/setup.sh  # 构建、配置模型/思考等级、选择并注册 suite
./scripts/evals/web.sh    # 启动 API + Web，供人工测试
./scripts/evals/run.sh    # 运行所选 suite，默认上传 Experiment
```

注册会上传任务指令和参考答案，评测默认还会上传实际回答，请只使用允许上传的数据。配置、历史和任务产物保存在容器数据卷中，报告写入宿主机 `evals/output/`。容器不提供对不可信代码的安全隔离，也不要挂载生产凭据或 Docker socket。

详细参数、进阶题、报告及维护见 [OMT 评测](docs/evals.md)；远程访问与数据清理见 [Docker Linux 测试环境](docs/quickstart.md#docker-linux-测试环境)。

## 可选知识库

知识库默认不安装、不启用，按需安装并显式配置：

```bash
./scripts/setup.sh --with-knowledge-base
export OMT_CLI_MCP_SERVERS="$(python3 scripts/knowledge-base-config.py)"
./scripts/start-cli.sh
```

上述配置仅连接已有知识库，不会自动构建资料。首次构建、Ollama 要求、API 接入与数据库目录约束见 [插件接入](docs/knowledge_base/plugin.md)。CLI 与 API 的 MCP 配置互不继承，多个进程不能同时打开同一 Qdrant 本地目录。

## 使用边界

- 前后端默认仅供本机访问；当前没有多用户隔离或 HTTP 鉴权。
- 会话互斥不是跨进程锁，**不要通过多个进程或 CLI/API 同时运行同一会话**。
- 失败或取消后保留上下文，可在原会话输入“继续”发起下一轮；不会自动重发旧输入或重放旧工具。停止接收或网络断开不保证工具立即停止，也不会撤销已产生的副作用。
- Docker 是测试工作台，不是安全沙箱；只在可信目录使用可信任务与工具。

## 文档与开发

| 主题 | 入口 |
| --- | --- |
| 完整文档索引 | [文档导航](docs/README.md) |
| 安装、启动与故障定位 | [快速开始](docs/quickstart.md) |
| 模块关系与运行方式 | [整体架构](docs/architecture.md) |
| 环境、配置与离线检查 | [开发说明](docs/development.md) |
| CLI 与后端使用 | [后端文档](docs/omt/README.md) |
| 前后端唯一接口契约 | [HTTP / SSE 契约](docs/omt/frontend-api.md) |
| 评测注册、执行与报告 | [OMT 评测](docs/evals.md) |
| 题目范围与客观验收 | [基础回归题目](docs/evals-test-inventory.md) · [Agent 进阶题](docs/evals-agent-boundary.md) |
| 历史与原项目目录 | [迁移记录](docs/migration.md) |
