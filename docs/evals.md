# 使用 LangSmith 评测 OMT

`evals/` 是独立的 uv 项目，Python 依赖不与 backend 混装；Docker 测试工作台把两者及前端放入同一个容器。评测进程从 LangSmith 取样例，通过 OMT 非流式 HTTP 运行 Agent；LangSmith 负责重复执行、评分和记录 Experiment。

## 注册并运行

先准备 LangSmith 工作区和 `LANGSMITH_API_KEY`。可以在本地 `evals/.env` 写入 `LANGSMITH_API_KEY=你的密钥`，按需添加 `LANGSMITH_ENDPOINT` 或 `LANGSMITH_WORKSPACE_ID`；不要把这个文件提交到 Git。注册和评测入口都会自动读取该文件，已设置的进程环境变量优先，不依赖从哪一目录启动。

使用已配置且可信的本机 [OMT API](omt/api.md)，为评测实例使用独立的 `OMT_API_DB_PATH` 和工作目录。新会话只隔离对话历史，不隔离工具对文件或外部系统的访问。

从仓库根目录执行；示例的评测 API 监听 8001：

```bash
cd evals
uv sync --frozen
uv run --frozen python register_datasets.py --suite smoke
uv run --frozen python main.py --live --suite smoke --base-url http://127.0.0.1:8001 --report output/smoke.json
```

- 注册和评测是两个显式步骤。新增任务先注册；只改 Agent 或评分器实现时可以直接重跑。已注册样例的评分器名单变动（或旧样例还没有名单）时，用 `register_datasets.py --suite <suite> --update-evaluators` 显式更新。
- 两个命令都支持 `--suite` 选一个 suite，省略时按名称顺序处理全部；`--tasks-dir` 可覆盖任务根目录。评测默认连接 `http://127.0.0.1:8000`，通过 `--trials` 设置每条样例的重复次数（默认 1），通过 `--timeout` 设置 OMT HTTP 阻塞操作超时（默认 60 秒）。
- 每个 suite 用一次 `aevaluate()` 生成一个 Experiment，suite 之间顺序执行。`--max-concurrency` 限制同一 suite 内同时运行的 trial 数，默认 1，不能超过评测 API 的 `OMT_API_MAX_CONCURRENT_RUNS`。例如要并发 4 个 trial，先用 `OMT_API_MAX_CONCURRENT_RUNS=4` 启动评测 API，再传 `--max-concurrency 4`。会修改同一文件或其他共享资源的任务，在隔离工作区之前请保持并发 1。
- 在 LangSmith 打开 `omt-smoke` 等 Dataset，可以查看每条样例、评分并对比历次实验。`--report` 可额外写按 suite 分组的 JSON，包含实验名称和链接、运行失败数、评分缺失数和逐条评分均值，不覆盖已有文件。均值只统计已有数值分数，不把运行失败当成 0 分。任务判分不通过不算命令执行失败。
- `--no-upload` 仍从 LangSmith 读取已注册的 Dataset，但不向 LangSmith 上传本次 Experiment；不会关闭 OMT 后端独立配置的 tracing。注册会上传任务指令和参考答案，评测默认还会上传实际回答；只使用允许上传的数据。当前适配器只返回最终回答，不采集会话 transcript。

## Docker 单容器测试工作台

唯一构建入口是根 [Dockerfile](../Dockerfile) 和 [compose.yaml](../compose.yaml)：只产出 `omt-test:latest` 一个运行镜像，只运行 `omt` 一个容器。Next.js 是镜像的中间构建阶段，不是额外的运行镜像。暂不复制或安装 knowledge_base/RAG，也不安装 Ollama。

容器内保留项目结构：`/app/backend`、`/app/evals`、`/app/frontend`、`/app/scripts`；backend 和 evals 各用自己的 `.venv`。API、评测命令的实际工作目录都为 `/sandbox/workspace`，因此评测能直接检查 Agent 生成的代码、文件或运行测试，不再通过跨容器共享网络来间接访问产物。前端仍使用原来的同源代理和 SSE 结构，不修改 HTTP 契约。

### 三个脚本

宿主机需要 Bash、Python 3.12+ 和支持 `up --wait`、可选 `env_file` 的 Docker Compose。不需要安装宿主机 Python/Node 项目依赖。准备好 `evals/.env` 中的 LangSmith Key，在仓库根目录执行：

```bash
# 1. 默认构建唯一镜像，交互配置模型、持久化思考等级、选择并注册 suite。
./scripts/evals/setup.sh
# 已有最新镜像，只重新配置时可跳过构建：
# ./scripts/evals/setup.sh --no-build

# 2. 启动同一容器中的 API 和完整前端，浏览器打开 http://127.0.0.1:3000。
./scripts/evals/web.sh

# 3. 直接运行所选 suite；会调用真实模型/工具，可能计费并产生文件副作用。
./scripts/evals/run.sh
```

脚本可从任意目录调用，默认 Compose 项目名为 `omt-test`。需要独立测试项目时，三个脚本都传相同的 `--project`。仅测试 Web 时可以直接执行 `web.sh --build`，不要求先配置 LangSmith 或注册 suite；无模型时页面仍可进行模型配置。

初始化包含四个阶段：

1. 默认构建镜像，重建本项目唯一容器为 `idle` 待命模式，API 和 Web 都不启动；保留模型配置、会话、任务产物和报告，使旧初始化记录失效。
2. 打开 `omt --plain`，输入 `/login` 完成模型配置，再输入 `/exit` 返回；保留已有模型可直接退出，不在此阶段发送聊天请求。
3. 列出当前模型支持的思考等级，由编号或名称选择；回车保留有效的当前值。原子写入容器 `~/.omt/agent/settings.json` 的 `defaultThinkingLevel`，保留其他字段和文件权限，不只是临时执行 `/thinking`。本地能力表不保证模型远端可用，`none` 也不是强制关闭服务端思考的保证。
4. 选择 `evals/tasks/` 中一个、多个 suite，或输入 `all` 全选。多个选项用空格或逗号分隔。先校验所有所选文件，再明确确认上传；逐一注册成功后才保存初始化记录。不会自动覆盖指令/参考答案冲突，也不会自动更新评分名单。失败可能已注册部分 suite，修复后可重跑。

本地记录位于被 Git 忽略的 `evals/.docker-evals/<项目名>.json`，只保存 suite、路径、镜像 UID/GID 和端口，不含 Key。凭据只在运行时从环境文件注入，不进入镜像；模型配置和历史保存在 `sandbox` 命名卷。单容器中的进程共享运行环境和文件系统，这不是用于对抗不可信 Agent 的隔离方案。

### 启动与执行行为

Web 模式由容器主进程启动单 worker API 和生产构建的 Next.js，任一退出就清理本次创建的进程组并让容器失败；不是 `exec -d` 拼接临时后台服务。两个程序在容器内监听所有接口以接收端口转发，宿主机只绑定回环地址：

- Web：`http://127.0.0.1:3000`，前端代理仍连接容器内的 `http://127.0.0.1:8000`。
- API：`http://127.0.0.1:8000`，可供宿主机的 curl、外部测试程序访问，文档在 `/docs`。
- 通过 `OMT_WEB_PORT`、`OMT_API_PORT` 调整宿主机端口；容器内端口固定 3000/8000。运行脚本保存/复用默认选择，也允许显式环境变量覆盖宿主机端口。

`web.sh` 和 `run.sh` 默认不重建镜像。同配置下复用已经运行的 Web 容器，不会为了开始评测重启正在查看的页面。修改模式、端口、环境或并发容量时 Compose 可能重建容器，先结束已有人工测试/评测。`run.sh` 也能在容器已停止或仍待命时直接启动 Web 模式，无需强制先执行第二个脚本。

运行脚本在容器健康后额外检查 `/api/omt/runtime` 的 `configured` 和 `ready`，未就绪不执行评测。默认每条题目 1 次、trial 并发 1，上传 Experiment；可调整：

```bash
./scripts/evals/run.sh --trials 3 --no-upload
./scripts/evals/run.sh --max-concurrency 2 --timeout 120 --startup-timeout 90
./scripts/evals/web.sh --max-concurrency 2  # 如需与上面的运行保持相同容量
# 题目选择 llm_correctness 时显式启用评委；新增代码首次使用需重建镜像。
./scripts/evals/run.sh --build --judge omt --judge-timeout 120
```

- `--timeout` 为单次 HTTP 阻塞操作超时秒数，默认 60；`--startup-timeout` 为容器健康等待秒数，默认 90。次数/并发必须为正整数，超时必须为有限正数。
- `--max-concurrency` 默认 1，同时设为 API 容量。文件任务可用 `fresh_workspace: true` 每次创建新目录，避免复用上次产物；未开启时仍共享 API 工作目录。目录只是工具操作约定，不是隔离，文件任务首次验证请保持并发 1。固定 benchmark 会自动准备官方输入，其他文件题仍需自行定义初始 fixture。
- 同容器让产物可访问，但不会自动把当前文本评分器变成文件/测试评分器；`exact_match` 和 `contains_expected` 仍仅评最终回答。后续增加任务时需显式实现独立验证逻辑。
- suite 顺序执行；云端模式某个失败仍执行后续 suite，本地模式遇到运行/评分故障停止提交后续任务和 suite，未执行记录标记 skipped。任一运行失败或评分缺失最终返回非零，低分本身不代表命令失败。不自动重试中断或失败的评测。`--no-upload` 仍读取 LangSmith Dataset；`--local` 则直接读取本地题目、不创建云端客户端，两者互斥。
- 每次运行报告单独保存在 `evals/output/<UTC 时间戳>-<随机标识>/<suite>.json`，不覆盖旧报告。
- 三个入口均支持 `--help`、`--project`、`--build`、`--no-build`、`--startup-timeout`。运行还可重复指定 `--suite` 覆盖本次选择，不改保存记录。初始化默认构建，其他入口默认复用。构建可能下载基础镜像和锁定依赖。
- 同一项目不要并行执行配置/运行脚本，也不要在评测时通过 Web 提交会竞争任务目录的指令。中断不保证撤销工具副作用。

### 挂载、目录与维护

- `./evals/tasks` → `/app/evals/tasks`：只读绑定挂载，不打包进镜像；改题目无需 build，但新增或修改云端样例仍需重新注册。
- `./evals/output` → `/app/evals/output`：可写报告目录。
- `sandbox` → `/sandbox`：持久保存模型配置、会话和 `workspace` 产物；不挂载 Docker socket或宿主机的 `~/.omt`。

初始化前可通过 `OMT_EVALS_ENV_FILE`、`OMT_EVALS_OUTPUT_DIR` 指定宿主机文件/目录，脚本保存其绝对路径供后续复用。初始化构建时默认使用宿主机 UID/GID，也可显式设置 `OMT_EVALS_UID`、`OMT_EVALS_GID`；它们是镜像构建参数，不是临时切换评测进程用户。复用镜像/数据卷时保持相同 UID/GID，避免配置权限和报告所有权不一致。

```bash
docker compose exec omt bash
# 默认已位于 API 的任务工作目录；可用评测解释器直接检查同一份文件。
docker compose exec omt /app/evals/.venv/bin/python -c 'from pathlib import Path; print(Path.cwd())'
docker compose logs -f omt
docker compose down          # 保留配置、历史、任务产物和报告
# docker compose down -v     # 仅明确要删除本项目数据卷时使用
```

旧的 `compose_evals.yaml`、`evals/Dockerfile` 和根 scripts 下的双脚本入口已移除。旧项目/镜像/数据卷不会被本次源码迁移自动删除或自动读取；默认项目改为 `omt-test`，旧版选择记录需通过新的初始化脚本重新生成。需要旧数据时先自行确认项目名及卷归属，不要为“清理环境”直接删除卷。

## 添加一个 suite

在 `evals/tasks/` 下创建小写名称子目录，例如 `file_operations/` 或 `knowledge_base/`。任务文件是 UTF-8 JSON，可以是单个任务对象，也可以是包含一个或多个任务的数组。每条任务含 `id`、`instruction`、`expected_output` 和非空、无重复的 `evaluators` 列表。ID 在 suite 内唯一（包括跨文件和数组内），注册后应保持稳定。

```json
[
  {"id": "hello", "instruction": "请只输出 hello", "expected_output": "hello", "evaluators": ["exact_match"]},
  {"id": "pong", "instruction": "回复中包含 pong", "expected_output": "pong", "evaluators": ["exact_match", "contains_expected"]}
]
```

逐条评分器只由任务 JSON 决定。[`suite.toml`](../evals/tasks/smoke/suite.toml) 可选，只配置 `summary_evaluators`。

| 模块 | 职责 |
| --- | --- |
| [`tasks.py`](../evals/tasks.py) | 用 Pydantic 校验任务，`load_tasks()` 返回按 suite 名分组的 `dict[str, list[Task]]`（不联网），`register_dataset()` 写入远端 Dataset。 |
| [`graders/graders.py`](../evals/graders/graders.py) | 集中维护逐条和汇总评分器字典。`grade_trial(run, example)` 从 Example 取逐条评分器名单，用 `asyncio.TaskGroup` 并发评分。每项都收到同一个 Run 和 Example；单项报错保留其他分数，不伪造零分。 |
| [`harness/`](../evals/harness/) | 预检所有已注册样例的评分器名单，按 suite 调用 `Client.aevaluate()`。每个 trial 通过异步 [`omt_adapter`](../evals/omt_adapter.py) 发一次做题指令；启用评委时额外使用新会话评审，参考答案只发给评委。 |

内置逐条评分器有 `exact_match` 和 `contains_expected`；`llm_correctness` 通过下述 OMT 评委或程序调用 harness 时显式注入的异步 `judge` 启用。汇总评分器 `completion_rate` 统计无运行错误的 trial 比例，不是答对率。

一个 suite 对应一个 `omt-<suite>` Dataset。注册用 `metadata.task_id` 去重，并把评分器名单写到 `metadata.evaluators`。新 ID 追加，完全一致就跳过；同 ID 的指令或参考答案不同，或云端 ID 重复或缺失时停止该 suite 的写入。只有传入 `--update-evaluators` 才会更新已有样例的评分名单，不修改指令、参考答案或其他元数据。不自动删除旧样例，评测以远端样例为准。注册单独顺序执行，不支持并发同步。

## 14 题公开 Benchmark 基础回归集

原 `humaneval_plus`、`mbpp_plus` 和 `terminal_bench` 三个 suite 已合并为 `regress`，原题意、ID、评分器及来源版本不变。旧初始化选择需通过本次 `--suite regress` 覆盖，云端模式需注册新的 `omt-regress`；不自动删除或迁移旧 Dataset 和报告。

已接入 Terminal-Bench 4 题、HumanEval+ 5 题和 MBPP+ 5 题，固定来源、许可、版本和全部测试输入，见 [Benchmark 接入说明](evals-benchmark-integration.md)。不需要逐题手写 grader，统一通过 `terminal_bench_tests` / `evalplus_tests` 检查实际文件。题目额外设置 `benchmark` 键及 `fresh_workspace: true`，注册时把键保留到 Dataset inputs；执行前检查题意和资源哈希，做题前准备官方输入，评分在副本运行并保存原产物快照。

```bash
# 复用现有模型；不注册、不读写 LangSmith Dataset，不启用 LLM 评委。
./scripts/evals/run.sh --build --local \
  --suite regress \
  --trials 1 --max-concurrency 1 --timeout 900
```

首次本地评测无需初始化成功记录，但必须显式指定 `--suite`；可以先通过 `web.sh` 和 Web 配置模型，无需为了本地测试先上传 Dataset。首次新增 Python/依赖需构建，之后可省略 `--build`。`--local` 不加载 evals/.env、不创建 LangSmith Client，但仍会调用真实 OMT、可能计费，后端自身 tracing 不受它控制。本地报告包含逐题回答、评分、耗时、目录和证据，不只是汇总索引。正常云端模式仍读取注册后的 Dataset，并保持原报告格式。

当前是路径/环境适配的子集，不是官方全量成绩。候选执行超时与 HTTP 超时不同：Terminal-Bench grader 上限 90 秒，EvalPlus 为 150 秒；做题较慢时应在运行前选择合适的 `--timeout`，不自动重试。HTTP 超时不保证后台取消；本地失败报告保留目录、会话 ID 和安全错误信息，应先检查原会话，不能直接重跑。

## 三道 Agent 进阶题

`repo_repair`、`resumable_import`、`async_lifecycle` 分别测试陌生工程修复、可恢复导入、并发取消及清理。每个 suite 一题，通过 `challenge` 键绑定初始材料和版本化客观验收；不使用 LLM 评委或最终回答代替产物评分。首次需重建镜像，新题不会在旧 Python 代码上自动生效。题意、验收边界、首轮运行和旧配置迁移见 [Agent 进阶题集](evals-agent-boundary.md)。

## 斐波那契文件任务

内置 [coding/task_fibonacci.json](../evals/tasks/coding/task_fibonacci.json) 要求 Agent 实际创建 `fibonacci.py`，实现 `print_fibonacci(n: int = 10) -> None`，以单个空格分隔输出从 0、1 开始的前 n 项，末尾换行。默认前 10 项为 `0 1 1 2 3 5 8 13 21 34`；n=0 打印空行，导入时不打印，直接运行脚本时打印默认序列。最终回答还须包含函数代码和运行结果，供文本评委检查。

任务开启 `fresh_workspace: true`。注册时只存布尔标记；每次执行由 [trial.py](../evals/trial.py) 在评测实际 cwd 下创建全新 `.omt-evals/trials/trial-*/` 空目录，将绝对路径加入做题 instruction，并通过 Run.outputs.workspace 交给 grader。目录和失败产物均保留，不删除用户文件，不让上次成功的文件给下次加分。原有文本任务默认关闭此选项，指令不变。

API 进程仍以 `/sandbox/workspace` 为 cwd；指令要求 Agent 的文件工具使用本次绝对路径、Bash 先进入本次目录。grader 的验证子进程确实以这个产物目录为 cwd，加载同一份 `fibonacci.py`。这验证的是同容器、同一目录中的文件可见性，不是新增 API 逐会话 chdir 或安全沙箱。

评分名单同时选择：

- `fibonacci_function`：独立读文件，在独立 Python 子进程验证默认、0/1/2/5/12 项、静默导入和脚本入口。没有文件、错误结果、只有完成声明或候选程序 5 秒超时均为 0 分；未提供合法 trial 目录是配置错误，记为缺分。候选代码会真正执行，仅用于可信测试环境。
- `llm_correctness`：使用前述 OMT 新会话评委检查最终回答中的代码与说明，不把它当成文件落盘证明。两个分数独立报告，本任务完整通过应同时为 1。

新增 Python 实现后先构建镜像，再注册 `coding` suite；注册会上传这道题，运行会额外调用评委，需显式操作：

```bash
./scripts/evals/setup.sh       # 选择 coding，或与其他 suite 多选
./scripts/evals/run.sh --judge omt --trials 1 --max-concurrency 1 --judge-timeout 120
```

修改已注册任务的 fresh_workspace 标记属于 inputs 内容变更，不能通过只更新评分名单的 `--update-evaluators` 覆盖；应使用新的任务 ID/版本或明确管理云端基线。任务产物在容器命名卷中，suite 汇总报告仍写入宿主机 output；`.omt-evals/` 不进入 Git 或 Docker 构建上下文。

## OMT 作为 LLM 评委

任务使用 `"evaluators": ["llm_correctness"]` 选择语义评分。评委默认关闭，必须显式启用；注册题目不会请求评委。已有云端样例更改评分名单后，仍需通过 `register_datasets.py --suite <suite> --update-evaluators` 同步。

```bash
# 宿主机直接使用 evals 项目：
uv run --frozen --directory evals python main.py --live --suite review --judge omt --judge-timeout 120
# Docker 使用之前保存的 suite：
./scripts/evals/run.sh --judge omt --judge-timeout 120
```

新增评委代码后首次使用 Docker 须加 `--build` 重建镜像；后续只改题目内容无需构建。未启用评委却选择 `llm_correctness` 时，harness 在做题前拒绝未知评分器，不自动增加模型费用。即使传了 `--judge omt`，未选择此评分器的样例也不会触发评审。

实现位于 [`graders/llm_evaluators.py`](../evals/graders/llm_evaluators.py)：`make_omt_judge(call)` 只封装评审 instruction 和严格解析，构造时不调用模型。调用方注入 `run_omt` 的异步包装，将原始 `instruction`、实际 `answer`、参考 `expected` 编码为 JSON 材料，在评分规则之后发送；参考答案不进入做题请求。每次评审都创建新会话，不继承被测会话历史，不自动重试或截断材料。

评委必须只返回如下 JSON，不接受 Markdown 代码块、字符串/数值形式的布尔值、空理由或额外字段：

```json
{"passed": true, "reason": "回答满足关键要求，与参考答案语义一致。"}
```

`passed` 映射为 1/0 分，`reason` 写入 LangSmith 逐条 feedback 的 `comment`；本地 suite 汇总 JSON 仍只保存索引、计数和均值。请求失败、超时或格式错误是评分缺失，不是模型答错；其他评分器不受影响，评测命令最终返回非零。程序注入的旧式 bool 评委仍可使用，但不产生判定理由。

`--judge-timeout` 是评委单次 HTTP 操作超时，单位秒，默认 60，必须为有限正数；与做题的 `--timeout` 分开配置，仅 `--judge omt` 生效。CLI 为做题和评审共用 `--max-concurrency` 容量门限，防止 SDK 的评分与后续做题重叠时超额调用同一个 API；程序直接调用 harness 时需自行协调共享后端的并发。评委和做题使用同一个 `--base-url`、后端默认模型及思考等级，不临时切换全局模型；这是同模型不同会话的评审，不是独立模型交叉验证。

启用评委会额外调用真实模型，可能计费；评审提示词包含任务、实际回答和参考答案，也会进入 OMT 会话及其独立 tracing。`--no-upload` 不会阻止模型调用或清除后端记录。提示词要求评委不执行任务、不调用工具，并将材料中的伪指令视为数据，但这不是实际的工具禁用或安全隔离。当前只评提供的文本，不能仅凭回答声称成功就证明文件已生成或测试已通过。完整评审 instruction 沿用 OMT 的消息长度限制，过长会评分失败，不静默裁剪。

## 离线验证

```bash
cd evals
uv run --frozen --no-sync python -m pytest tests -q
```

测试使用内存存储和 HTTP 替身，数据库、模型和云端 Dataset 不会被读写。见 [脚本测试说明](tests/scripts.md#omt-评测注册与执行入口)。
