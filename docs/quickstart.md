# 快速开始

以下命令从仓库根目录执行。需要 Python 3.12+、uv、Node.js 22.19+、npm 和 Bash；不自动安装系统软件。

## 安装和启动

```bash
./scripts/setup.sh
./scripts/start-cli.sh
```

默认使用全屏 TUI，`--plain` 切换逐行模式。无模型配置时按 F2 或输入 `/login`；普通启动只检查本地配置，显式登录会查询厂商模型目录，提交普通消息才会调用聊天模型并可能执行工具。

使用 Web 时运行：

```bash
./scripts/start-web.sh
```

打开 http://127.0.0.1:3000。API 默认在 http://127.0.0.1:8000；缺少模型配置时可在页面添加模型，健康检查只代表 API 存活。Ctrl+C 会关闭本次启动的 API、Web 及其子进程。

```bash
./scripts/start-web.sh --api-port 8001 --port 3001 --timeout 60
./scripts/start-api.sh --port 8001
```

也可使用环境变量 OMT_API_PORT / OMT_WEB_PORT。Web 脚本优先使用命令行参数，并让 Next.js 连接本次启动的 API；它不会复用已运行的 API。后端或前端端口占用、依赖缺失、API 超时或任一进程退出时会明确失败，并清理本次创建的进程。

CLI/API 的 cwd 保持为调用命令时所在目录。要操作其他项目，先切换目录，再使用脚本绝对路径；不要用 cd 到 backend 作为安装定位方式。已有会话仍只在原工作目录下列出。

## Docker Linux 测试环境

根目录只有一个 [Dockerfile](../Dockerfile) 和一个 [compose.yaml](../compose.yaml) 构建入口，最终只有一个镜像 `omt-test:latest` 和一个 `omt` 容器。backend、evals、完整前端处于同一文件系统；暂不包含知识库/RAG 或 Ollama。前端仍保留 Next.js、同源代理、SSE 和生产构建，不改为简化页面。

需要 Linux Docker Engine 和 Docker Compose（支持 `up --wait` 和可选 `env_file`）；使用脚本还需宿主机 Bash、Python 3.12+，不必在宿主机安装项目依赖。从仓库根目录执行：

```bash
# 仅启动 Web 人工测试，不要求配置 LangSmith；首次构建会下载依赖。
./scripts/evals/web.sh --build
```

打开 [http://127.0.0.1:3000](http://127.0.0.1:3000)，点击「未连接」→「连接本机后端」，再从左侧「添加模型」配置。模型未配置也能进入页面；容器健康仅表示 API 和前端存活。宿主机也可直接访问 API，例如：

```bash
curl http://127.0.0.1:8000/health
# Swagger 文档：http://127.0.0.1:8000/docs
docker compose exec omt bash
```

如果需要 LangSmith 自动评测，先准备 `evals/.env`，按顺序运行：

```bash
./scripts/evals/setup.sh  # 构建、CLI 配置模型/默认思考等级、选择并注册 suite
./scripts/evals/web.sh    # 启动 API + Web，供外部人工测试
./scripts/evals/run.sh    # 开始真实评测，可能计费
```

完整参数、注册规则及报告位置见 [Docker 单容器测试工作台](evals.md#docker-单容器测试工作台)。初始化后容器先待命，未启动 API/Web；运行脚本会在需要时自动启动，不必手动后台执行 `omt-api`。两个 Python 项目各保留自己的虚拟环境，评测从 `/sandbox/workspace` 执行，可直接检查 Agent 的文件。

也可以直接使用 Compose；首次准备挂载目录，构建 UID/GID 与宿主机一致，后续复用镜像和卷时保持一致：

```bash
mkdir -p evals/output
export OMT_EVALS_UID="$(id -u)" OMT_EVALS_GID="$(id -g)"
docker compose up --build -d --wait
```

Web/API 在容器内监听所有接口接收端口转发，宿主机只绑定回环 3000/8000。可以通过 `OMT_WEB_PORT`、`OMT_API_PORT` 更换宿主机端口。远程访问可保持回环绑定，在自己的终端执行 `ssh -N -L 127.0.0.1:3000:127.0.0.1:3000 user@服务器`，再打开本机浏览器；当前无鉴权，不要将这些端口暴露到公网。

Agent 默认在 `/sandbox/workspace` 执行，与评测共用 cwd，不提供任务级文件隔离。`sandbox` 卷保存 `~/.omt`、历史和工作目录；`evals/tasks/` 只读挂载，`evals/output/` 可写挂载。修改题目不需要重新构建；修改程序源码需要构建。容器默认可出网，不用于执行不可信代码，不放生产凭据，也不挂载宿主机用户配置或 Docker socket。

```bash
docker compose logs -f omt
docker compose down       # 停止/移除容器，保留卷和宿主机报告
docker compose down -v    # 删除本项目的模型配置、历史和工作文件；请谨慎
```

默认项目名为 `omt-test`；三个脚本若使用自定义 `--project`，手动 Compose 命令也须传相同的 `-p`。旧双容器项目的数据不会自动迁移或删除。

## 本机生产模式

两个终端分别运行，端口及 OMT_BACKEND_URL 保持一致：

```bash
./scripts/start-api.sh
```

```bash
npm --prefix frontend run build
npm --prefix frontend start
```

独立启动 Next.js 可在 frontend/.env.local 中设置服务端 OMT_BACKEND_URL；`start-web.sh` 则为它创建的前端进程直接注入对应 API 地址。

## 知识库与故障定位

知识库是可选插件，安装和构建见 [插件接入](knowledge_base/plugin.md)。setup 默认只安装 backend/frontend，不下载 Ollama 模型或导入资料。真实用户配置留在 `~/.omt`；需要 Python/Node 依赖更新时重新运行 setup。

启动失败先查看本机端口、依赖安装状态及终端中的 API 日志。API 未就绪和 API 进程不存在是两种状态；`/health` 成功也不保证模型可调用。详细配置见 [开发说明](development.md)。
