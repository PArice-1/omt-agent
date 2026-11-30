# 整体架构

本仓库统一 Git、文档与开发入口，三个模块保留独立的依赖和运行入口。

```mermaid
flowchart LR
    Browser[frontend 浏览器] --> Proxy[Next.js 同源代理]
    Proxy --> API[backend HTTP / SSE]
    CLI[backend CLI / TUI] --> Core[Agent 与会话核心]
    API --> Core
    Core -. 显式 MCP 配置 .-> MCP[knowledge_base MCP 适配]
    MCP --> KB[构建与检索核心]
    KB --> DB[本地 Qdrant]
```

## 模块与依赖

- `backend/`：Python `omt` 包，包含 CLI、HTTP API 与共用核心。默认 MCP 配置为空，不导入或定位 knowledge_base 的内部代码。
- `knowledge_base/`：Python `rag_mcp` 包，具备资料构建、检索、评估及 stdio MCP 入口，可单独安装和运行。包名和命令保留，目录名不代表 Python 导入名。
- `frontend/`：Next.js + TypeScript，浏览器访问本机 Next.js 同源代理，再转发到 backend；浏览器不直接连接知识库。
- `scripts/`：Bash 负责项目定位和入口转发，Python 标准库负责 Web 进程生命周期与插件配置生成。

Python 项目各有一份 uv.lock，前端沿用 package-lock.json；共享 Git 不要求合并运行环境。CI 从根 `.github/workflows/` 执行各模块检查。

## 启动、配置与存储

CLI/API 使用 `uv run --project` 选择安装位置，保留调用者 cwd；工具范围和会话归属仍基于实际 cwd。Next.js 在 frontend 目录启动。Web 脚本检查两个端口后启动单 worker API，只以 `/health` 确认存活，再启动前端；模型配置未就绪不阻止打开配置页面。

Web 脚本为 Next.js 注入与本次 API 端口一致的 OMT_BACKEND_URL，覆盖本次进程继承的同名配置；独立运行 Next.js 时仍遵循 frontend/.env.local。启动失败、子进程退出、SIGINT、SIGTERM 或终端关闭的 SIGHUP 均触发对本次创建的 API/Web 进程组的清理。

模型认证、默认模型与会话库继续使用 `~/.omt`，迁移不改写用户数据，也不改变已有会话按工作目录归属的规则。不同进程的会话互斥仍不是跨进程锁，CLI/API 不应并发继续同一会话。

Docker 测试入口统一为根 Dockerfile 和 compose.yaml：一个 `omt-test:latest` 运行镜像、一个 `omt` 容器，包含 backend、evals 和完整 Next.js 前端，不安装 knowledge_base/RAG。两套 Python 依赖仍由各自锁文件和虚拟环境管理。API 和 evals 都以 `/sandbox/workspace` 为 cwd，后者可直接检查 Agent 生成的文件；前端代理仍连接回环 API，宿主机只开放回环 3000/8000 以供浏览器和外部测试程序访问。容器主进程统一处理 API/前端启动、失败及退出清理。启动、远程访问及数据清理见 [Docker Linux 测试环境](quickstart.md#docker-linux-测试环境)。

`scripts/evals/setup.sh` 默认构建并启动待命容器，交互配置模型、持久化思考等级、注册所选 suite；`web.sh` 启动同容器的 API 和前端；`run.sh` 检查模型就绪后开始真实评测，同配置下复用 Web 容器。`sandbox` 卷保存模型配置、历史和任务产物；题目 `evals/tasks/` 只读挂载，报告写回 `evals/output/`；不含凭据的本地选择记录放在被 Git 忽略的 `evals/.docker-evals/`。这是一套测试工作台，不提供安全隔离。固定 benchmark 的 14 道基础题统一收纳于 `tasks/regress/`；另有三个自建进阶 suite，通过独立 `challenge` 键绑定初始工程/输入和客观验收。两类执行型题目每个 trial 创建新目录，专用执行评分器检查实际产物；未开启该流程的文本任务仍共享 API cwd，文本评分器不判断文件结果。详见 [Docker 单容器测试工作台](evals.md#docker-单容器测试工作台)。

## 可选插件

通过 OMT_CLI_MCP_SERVERS 或 OMT_API_MCP_SERVERS 显式启用，两个配置互不继承。配置生成脚本只输出 JSON，不创建目录、数据库或请求模型；未指定构建开关时只读使用已有资料库。

当前知识库仍采用 stdio，backend 的 MCP 客户端负责启动和关闭子进程。两个进程不能同时打开同一 Qdrant 本地目录；同时启用 CLI/API 插件时应分别指定数据库目录，独立构建。Streamable HTTP 共享知识库进程属于后续扩展，本次没有新增该传输。

模块细节见 [后端架构](omt/architecture.md)、[前端架构](frontend/architecture.md)、[知识库架构](knowledge_base/architecture.md)。接口的唯一权威来源是 [前后端契约](omt/frontend-api.md)。
