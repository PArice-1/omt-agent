# 安装与启动脚本测试

## 对象与目的

源码为 [scripts](../../scripts/)，测试为 [test_scripts.py](../../tests/test_scripts.py)。保证从任意工作目录、含空格的仓库路径启动时，依赖位置、Agent cwd、前后端地址及进程生命周期正确，且未启用插件时无需知识库目录。

## 场景

| 场景 | 输入 / 前置条件 | 预期 |
| --- | --- | --- |
| 帮助与缺依赖 | 未安装后端，执行 --help 或启动 CLI | 帮助可读；启动给出 setup 指引，不安装依赖或拉起服务 |
| CLI 参数与 cwd | 外部 workspace、含空格仓库、--plain | 转发参数，安装位置使用 backend，实际 cwd 保持 workspace |
| API 参数 | 非法/缺失端口或未知参数 | 启动前拒绝；正常端口及单 worker/回环参数由 Web 进程测试验证 |
| 默认安装与可选插件 | setup 无参数 / --with-knowledge-base | 分别只安装 backend/frontend，或额外安装插件，均使用锁文件 |
| 插件配置生成 | 含空格及中文的源/存储路径，构建开关开关两种情况 | 输出合法 JSON、绝对命令和 cwd；默认不构建，不创建资料或存储 |
| stdio 包装 | 临时安装的插件、传入存储路径 | 插件 cwd 固定，参数转发且 stdout 无额外文本 |
| Web 正常启动与信号 | API 就绪替身、Next 替身、SIGINT/SIGTERM/SIGHUP | 顺序正确，API 保留 cwd、Next 使用 frontend 目录，地址与端口一致；只清理本次进程组及其子进程 |
| Web 失败清理 | API 提前退出、API 超时、Next 失败 | 非零退出，前置失败不启动 Next，已经创建的进程及子进程关闭 |
| 领进程先退出 | uv/npm 型领进程退出，服务子进程需要短暂清理 | 继续等待整个进程组，子进程能完成退出写入，宽限期后才强杀残留进程 |
| 参数边界 | 非法端口、端口相同、非有限 timeout | 创建子进程前拒绝 |
| HTTP 存活与端口占用 | 隔离本机 HTTP 假 API，模型 ready=false，或已有端口 | 只以 /health 允许前端启动，已有端口拒绝；无 TCP 权限的环境明确跳过 |

HealthProbeTests 单独用 HTTP 响应替身验证只请求 /health、提前退出、超时以及占用端口错误转换。进程编排测试用文件就绪替身隔离网络，同时运行真实测试子进程并验证退出后的存活状态；真实 TCP 集成项在普通开发环境和 CI 中运行。

## 隔离与运行

测试复制脚本到 TemporaryDirectory，提供假 uv/npm/node 和临时安装目录；日志、cwd、显式配置的数据目录均隔离。假 API/Next 只休眠或返回固定 JSON，不导入 backend、不连接真实模型，也不修改原仓库环境。进程只针对测试创建的 PID/进程组发信号。

```bash
python3 -m unittest discover -s tests -v
shellcheck -x -P SCRIPTDIR scripts/*.sh scripts/evals/*.sh scripts/lib/common.sh
```

## Docker 单容器测试入口

根 [compose.yaml](../../compose.yaml) 和 [Dockerfile](../../Dockerfile) 只构建一个运行镜像、启动一个 `omt` 容器，包含完整前端、backend 和 evals，不包含 RAG。Docker 构建会下载基础镜像及锁定依赖，不纳入默认离线套件。真实镜像冒烟应使用独立项目、临时报告目录和空环境文件，绝不连接真实模型或 LangSmith：

```bash
(
  set -eu
  checks="$(mktemp -d)"
  mkdir "$checks/output"
  : > "$checks/empty.env"
  export OMT_EVALS_ENV_FILE="$checks/empty.env" OMT_EVALS_OUTPUT_DIR="$checks/output"
  export OMT_EVALS_UID="$(id -u)" OMT_EVALS_GID="$(id -g)"
  export OMT_WEB_PORT=13000 OMT_API_PORT=18000 OMT_CONTAINER_MODE=web
  compose_check() {
    docker compose --env-file /dev/null -f compose.yaml -p "omt-check-$$" "$@"
  }
  trap 'compose_check down -v; rm -rf -- "$checks"' EXIT
  compose_check config --quiet
  compose_check up --build -d --wait
  curl -fsS http://127.0.0.1:18000/health
  curl -fsS http://127.0.0.1:13000/api/omt/health
  compose_check exec -T omt /app/evals/.venv/bin/python /app/evals/main.py --help
  compose_check exec -T omt /app/evals/.venv/bin/python -c '
import json
import os
import sys
from pathlib import Path
from urllib.request import urlopen
sys.path.insert(0, "/app/evals")
from tasks import load_tasks
assert json.load(urlopen("http://127.0.0.1:8000/api/omt/runtime", timeout=3))["ready"] is False
assert Path.cwd() == Path("/sandbox/workspace")
assert not Path("/app/knowledge_base").exists()
assert not Path("/app/evals/.env").exists()
assert load_tasks(suite="smoke")["smoke"]
assert os.statvfs("/app/evals/tasks").f_flag & os.ST_RDONLY
Path("shared-check.txt").write_text("same-filesystem")
Path("/app/evals/output/check.json").write_text(json.dumps({"ok": True}))
'
  compose_check exec -T omt /app/backend/.venv/bin/python -c \
    'from pathlib import Path; assert Path("shared-check.txt").read_text() == "same-filesystem"'
  test "$(stat -c '%u:%g' "$checks/output/check.json")" = "$(id -u):$(id -g)"
  test "$(compose_check ps --services --status running)" = omt
  # 宿主机已安装 Playwright Chromium 时可增加真实浏览器只读检查：
  # node frontend/tests/integration/compose-connect.mjs 13000
)
```

预期 Web 和 API 都能存活、未配置模型；两个解释器在同一 cwd 读到同一文件；tasks 只读、报告归宿主机用户所有，镜像没有用户环境文件或 RAG。容器主进程统一管理 API/前端，停止时清理子进程。此检查不读取真实 `~/.omt`，不保存模型配置、不调用模型；只清理本次测试项目的卷和临时文件。

[浏览器检查](../../frontend/tests/integration/compose-connect.mjs)在 `127.0.0.1` 和 `localhost` 分别点击「未连接」→「连接本机后端」，断言无模型时能连接且不请求会话。它只允许 GET，不保存配置或提交消息；需要宿主机 Chromium 系统依赖。运行与未运行应分别报告，不能以离线替身通过代替镜像/浏览器联调结论。

## OMT 评测注册与执行入口

`evals/register_datasets.py` 按 suite 查找、创建或复用 LangSmith Dataset；`evals/main.py` 只评测已注册的样例，且调用真实 OMT 需要显式传入 `--live`。两者分别运行，详见 [评测说明](../evals.md)。

测试用内存 Dataset 验证单任务对象和任务数组、重复注册、追加、冲突保护及显式更新评分名单。用真实 LangSmith 异步 runner 验证同一 suite 内不同样例选择不同评分器、trial 并发上限和逐条/汇总反馈；用协程同步点验证同一 trial 内两个评分器确实并发且失败互不影响。两个命令入口都用临时 `.env` 验证配置加载和进程环境优先级，不读取用户凭据。命令行报告只写临时目录，HTTP 适配器用传输替身验证独立会话和原始回答。整个测试套件不访问真实网络或用户工作区。

[test_llm_judge.py](../../evals/tests/test_llm_judge.py) 串联公开 CLI、真实 SDK runner、OMT HTTP 适配器和统一评分入口，只替换云端存储及 HTTP 传输。覆盖新会话区分做题/评审、参考答案仅进入评审 instruction、Unicode/换行及伪指令作为 JSON 材料保留、通过/不通过和理由映射、单独评委超时、做题与评审合计并发不超过容量、未选择 LLM 评分器不额外调用。严格解析拒绝代码块、字符串/数值布尔、空理由、缺字段和额外字段；连接失败或解析失败保留其他 grader 分数，不自动重试、不伪造 0 分。非法评委超时在创建客户端前拒绝。

```bash
cd evals
uv run --frozen --no-sync python -m pytest tests -q
```

[test_fibonacci_task.py](../../evals/tests/test_fibonacci_task.py) 从实际任务 JSON 经注册替身进入真实 SDK runner，验证 fresh_workspace 标记保留、重复 trial 使用不同空目录、参考答案不发给做题 Agent，以及 Agent 和文件 grader 实际读取同一份代码。候选函数在执行时断言 cwd 就是文件所在目录；文本 LLM 评委使用替身。缺文件、只声称完成、硬编码默认结果、顶层打印、语法错误、进程提前退出和死循环均不能通过；默认 5 秒上限会清理测试进程并保留文件。所有产物均在临时目录，不请求真实模型或 Dataset。

[test_benchmarks.py](../../evals/tests/test_benchmarks.py) 逐题串联本地 runner、真实产物和上游执行器，要求 14 个官方参考解全过，缺文件与错误文件全不过。验证全部 base/plus 输入确实被执行、输入修改为 0 分、产物与测试副本分离、重复 trial 不复用成功、资源损坏在请求模型前失败、进程超时不沿用旧报告，以及本地 CLI 不创建云端客户端或加载凭据。补充传输失败后保留原 trial 目录/会话关联、停止提交其他任务并标记 skipped，任意第三方异常不泄露原文；非 UTF-8 候选文件为 0 分而非框架缺分。注册及真实 SDK runner 的替身存储保留 benchmark 绑定。异步取消的慢启动回归启动真实测试进程，延迟 800ms 后才开始任务，确保开始后发送 SIGINT 并观察清理，不依赖固定 sleep。全部使用临时目录，不调用真实模型。默认 pytest testpaths 限定 tests，避免误收集资源目录中的第三方验收测试。

[test_challenges.py](../../evals/tests/test_challenges.py) 通过公开任务加载、本地 runner、CLI 和真实 SDK runner 的存储替身，验证 `regress` 完整保留 14 题及三个新 suite 独立发现。三道进阶题的参考实现必须通过真实客观验收，初始工程或缺答案不能通过；不可变材料变更为 0 分，资源损坏在调用 Agent 前拒绝，候选验证只在副本中生成数据库。针对性错误候选覆盖事件冲突被吞掉、透支、故障注入未生效、输入前缀改写漏检、异步结果丢失以及重复取消打断清理。云端注册真实写入 `challenge` 和新目录标记后，经 SDK target 准备材料并评分；本地 CLI 不创建云端客户端或读取凭据。所有数据库、并行进程和报告均由测试在临时目录创建，不请求真实模型或 LangSmith。任务契约和验收范围见 [Agent 进阶题集](../evals-agent-boundary.md)。

### 三脚本构建配置、Web 与执行

入口统一在 [scripts/evals](../../scripts/evals/)：

- [setup.sh](../../scripts/evals/setup.sh)：默认构建唯一镜像、启动待命容器，CLI 配置模型、保存默认思考等级并注册选中的 suite。
- [web.sh](../../scripts/evals/web.sh)：启动同容器 API 和完整 Next.js，未配置模型或未注册 suite 也可使用。
- [run.sh](../../scripts/evals/run.sh)：复用/启动 Web 容器，检查模型就绪后运行选中的 suite。
- [runner.py](../../scripts/evals/runner.py) 是宿主机标准库编排；[container.py](../../scripts/evals/container.py) 是容器内部的主进程与健康检查入口，不是第二份构建配置。

[test_evals_scripts.py](../../tests/test_evals_scripts.py) 从含空格的临时仓库外部目录调用三个公开入口，用假 Docker 执行实际的容器内配置代码；HOME、题目、报告、云端 Dataset 和运行状态都在临时目录。覆盖唯一服务/构建、初始化默认构建与显式复用、模型配置校验、等级菜单及非法输入/EOF、原子写入与权限保留、凭据文件不变、suite 多选去重、注册失败不发布成功记录、默认/自定义项目、参数校验、Web 无配置启动及 API 未就绪阻止评测。evals 替身不注入项目 `PYTHONPATH`，项目模块仅放在模拟的 `/app/evals`；从共享 cwd 实际执行凭据检查、题集发现和校验，防止 `python -c` 缺少源码搜索路径的问题被替身掩盖。评测入口从 API 的同一工作目录读取替身产物，验证不同解释器而非不同容器；同配置下 Web 与评测复用容器，报告唯一且不覆盖，suite 失败后仍处理后续题集。验证 `--judge omt` 与独立的 `--judge-timeout` 转发到唯一容器的实际评测入口，默认不传评委参数，非法模式/超时在 Docker 操作前拒绝。补充 `--local` / 多次 `--suite` 的转发、去重和选择覆盖；缺少 LangSmith key 和初始化记录时仍可执行明确指定的本地题集，且不注册、不修改保存记录。本地 suite 故障停止后续提交，云端原有继续执行行为不变。

[test_evals_container.py](../../tests/test_evals_container.py) 通过真实测试子进程验证主进程先启动 API 再启动前端、实际 cwd、生产命令、回环代理上游，以及 SIGINT/SIGTERM/SIGHUP、API 提前退出、超时、Web 失败后的进程组清理。idle 不创建 API/Web；web 健康检查同时检查后端和前端代理，不请求模型。业务程序与就绪探针均使用替身。

```bash
python3 -m unittest discover -s tests -v
for script in scripts/evals/*.sh; do bash -n "$script"; done
shellcheck -x -P SCRIPTDIR scripts/*.sh scripts/evals/*.sh scripts/lib/common.sh
basedpyright --pythonversion 3.12 scripts/evals/*.py tests/test_evals_scripts.py tests/test_evals_container.py
```

实际初始化会写入用户选择和模型凭据、上传题目；实际评测会调用模型/工具，必须由用户明确运行，不纳入离线验证。重建模式或改变容量前应先结束人工测试；同项目不并行执行初始化和评测。fresh_workspace 文件任务每次创建新空目录并保留产物，不清空共享根目录或自动复制 fixture；另有 14 题公开 benchmark 的输入准备和可复用执行评分器，见 [Benchmark 接入说明](../evals-benchmark-integration.md)。

## 知识库 BM25 评估入口

`knowledge_base/evals/run_bm25.py` 提供 `python -m evals.run_bm25`：显式指定向量 JSON 报告，读取对应静止 Qdrant 快照的临时副本，复用问题及全部正相关 ID，导出新的 JSON/Markdown 对照报告。不会调用模型、改写原数据库或覆盖旧报告；K 和片段预算继承基线。此入口不属于需要 `--live` 的 OMT 评测。

`knowledge_base/evals/tests/test_bm25.py` 使用临时测试数据库和固定排名验证实际 BM25 检索、参数传递、评分/导出、源数据库不变及失败保护。默认测试不访问已保存的展示快照。详细场景见[知识库评估说明](../knowledge_base/evaluation.md#自动测试)。

```bash
uv run --frozen --no-sync --directory knowledge_base --group eval python -m unittest evals.tests.test_bm25 -v
```

## 限制

替身不证明真实模型、Ollama 或用户配置可用；TCP 测试通过不等于真实 backend 联调。真实代理和 SSE 转发由 frontend 的 test:proxy 验证。脚本依赖 POSIX 进程组，不支持原生 Windows shell。
