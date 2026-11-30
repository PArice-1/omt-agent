# 固定 Benchmark 资源与执行

本文说明已收纳为 `regress` suite 的 **14 题公开 benchmark 改编子集**，不是自造题，也不是官方全量榜单。自建的三道进阶题另见 [Agent 进阶题集](evals-agent-boundary.md)。模型/工具调用仍由 OMT 执行。各题的自然语言要求、实际验收范围和成绩解释见 [评测题目清单](evals-test-inventory.md)。题目 JSON 在 [tasks](../evals/tasks/)；固定来源、原始与导入后 SHA-256 在 [manifest.json](../evals/benchmarks/manifest.json)。

## 选题与版本

- Terminal-Bench 2.0：regex-log、log-summary-date-ranges、cancel-async-tasks、multi-source-data-merger；源码 commit `2fd12b88aafdd04a52c298e3940bcb189f9766d6`。
- HumanEval+ v0.1.10：HumanEval/0、1、13、27、31，分别涉及浮点距离、括号分组、最大公约数、大小写和素数。
- MBPP+ v0.2.0：Mbpp/6、7、8、11、12，涉及位运算、单词提取、列表变换、字符删除和矩阵排序。
- EvalPlus 验证引擎源码 commit `26d6d00bb1fd0fa37f39c99d5290da67891d1c5e`。

在请求 OMT 前已经固定全部 ID；不是依据 OMT 得分挑选题目。十道 EvalPlus 题保留全部 base/plus 输入，未缩减为示例或 mini 集。

## 来源与许可

- [Terminal-Bench 官方仓库](https://github.com/harbor-framework/terminal-bench-2)：[Apache-2.0](../evals/benchmarks/licenses/terminal_bench.txt)。原作者、task.toml 和源文件 canary 保留。
- [EvalPlus 官方仓库](https://github.com/evalplus/evalplus)：[Apache-2.0 及其 MIT 附加声明](../evals/benchmarks/licenses/evalplus.txt)。所复制执行器文件中的 OpenAI MIT 头保留。
- [HumanEval+ 发布包](https://github.com/evalplus/humanevalplus_release/releases/tag/v0.1.10) 与 [MBPP+ 发布包](https://github.com/evalplus/mbppplus_release/releases/tag/v0.2.0)。基础数据许可单独保留：[OpenAI HumanEval 的 MIT](../evals/benchmarks/licenses/human_eval.txt)（[许可来源](https://github.com/openai/human-eval/blob/b9453e8f1865df0a0057a1383767caa400acfbcf/LICENSE)）和 [Google MBPP 的 CC BY 4.0 署名](../evals/benchmarks/licenses/mbpp-notice.md)。框架仓库或增强数据卡的 Apache 标记不替代基础数据条款。

第三方数据与执行器保留原始语言和代码风格；本项目的准备、绑定、评分桥接和测试说明使用中文。不把本目录作为训练语料。

## 有意的适配

1. 所有题目使用每次 trial 的新目录，原 /app/ 路径重定位为 ./，原 /data/ 为 ./data/；原断言不放宽。
2. 日志 fixture 沿用官方确定性生成器和参考日 2025-08-12；不读取系统当天日期。
3. 日志参考解删除 apt 安装行；镜像本来就有 GNU grep/coreutils，参考解不应在离线测试里联网安装。
4. 异步取消测试原先固定等待 500ms，慢容器中会在解释器导入 asyncio 时提前中断，使官方参考解也失败。现在等待两个 Task started.（最多 5 秒）后发 SIGINT，把已消费 stdout 拼回原断言。并发、任务计数、取消后清理、完成时限等原断言均保留；这不是给候选补取消逻辑。对应回归覆盖 800ms 启动延迟。
5. 使用工作台 Python 3.12，而非所有题目的原始基础镜像；依赖统一由 evals/uv.lock 固定。数据合并使用 pandas 2.2.3、pyarrow 17.0.0。
6. EvalPlus 只 vendoring 验证所需的五个 Python 文件，不安装其生成器或模型 SDK，不引入 Ollama、Transformers、Torch、云执行服务。官方比较器保留浮点容差和特殊 oracle；当前所选五道 MBPP 的输入无需 tuple/complex 解码，不宣称任意其他题目可直接加入。

## 执行职责

- catalog.py：运行前核对全部资源哈希、题意哈希、已知键和必要依赖，不联网。
- prepare_case：复制/生成输入，不创建答案；输入基线哈希保存在 Run.outputs.fixture_hashes。
- run_trial：给 OMT 新会话发送目录、评测 Python 解释器和题意；不发送参考解。
- terminal_bench_tests / evalplus_tests：读取实际产物，先检查缺文件和输入改动，再保存产物副本/哈希，到临时目录运行上游测试。
- worker.py：Terminal-Bench 使用原 pytest；EvalPlus 使用原 untrusted_check，全部 base/plus 通过才为 1。参考期望只在验证进程计算。
- install_reference：仅供离线验收使用，真实做题与评分绝不自动调用。

缺文件、错误解、改动只读输入和候选执行超时为 0；资源、依赖、空测试集或执行框架故障缺分，不把环境问题算成 Agent 答错。参考解需全过，空目录与错误解需全不过，才能用于真实评测。分数低本身不导致 CLI 非零，执行/评分缺失会非零。

本地模式遇到运行错误或评分缺失后，未接纳任务标记 skipped，不继续提交后续题/suite；已经在途的调用不重试。错误报告保留目录、安全错误阶段/HTTP 状态及会话 ID，普通第三方异常不记录原文。HTTP 等待超时不保证后台取消；应先查看 runtime/会话，不能直接重跑。900 秒只是建议的 HTTP 操作等待上限，不是硬性模型预算或自动取消承诺。

验证在候选副本中运行，不给原目录补文件。任务目录相邻的 `trial-*.evidence/` 保存产物快照、SHA-256、verification.json 和 verification.log。不会删除原目录或其他 trial。

**不是安全沙箱。** 同容器的 Agent 仍可能访问评价资源；提示约定不等于权限隔离。EvalPlus 自带 reliability_guard 也不是完整安全隔离，仅在可信测试工作台使用。

## 使用

无需上传 Dataset 的本地模式（仍调用真实 OMT）：

```bash
./scripts/evals/run.sh --build --local \
  --suite regress \
  --trials 1 --max-concurrency 1 --timeout 900
```

第一次构建后可省略 --build。--suite 覆盖本次选择，不改之前保存的初始化记录。--local 不创建 LangSmith Client，不加载 evals/.env，不注册/读取/上传 Dataset；不等于阻止后端自身 tracing。报告含逐题回答、分数、耗时和产物位置，注意本地数据权限。

需要 LangSmith Experiment 时，先运行 setup.sh 选择并确认注册 regress suite，然后移除 --local；不应误把 --no-upload 当成本地模式。默认不启用 LLM 评委，客观测试已足够判断这些题。

## 本次接入验证

当前工作台使用 DeepSeek `deepseek-flash`、thinking `high`，每题一次实际做题，结果为 Terminal-Bench 4/4、HumanEval+ 5/5、MBPP+ 5/5；关闭 LLM 评委，没有注册/上传 Dataset 或创建云端 Experiment。这仅是预先选定的 14 题改编子集，不代表全量分数或稳定能力结论。

首次试跑把 HTTP 等待设为 180 秒，取消异步任务题超时后仍在后台运行，后续 11 个请求被 429 拒绝，留下空会话。保留这次原始失败报告后，从原异步会话的完成历史恢复结果（未重新 POST），确认后台空闲，再用 900 秒等待仅首次执行尚未接纳的 11 题。共 14 次实际做题，没有重复已接纳题目；创建的空会话不等于额外模型执行。此次发现也促成本地故障停止后续提交及保留会话关联的修正。

本地验收记录在 `evals/output/benchmark-complete-20261129T130656Z-171591b0/`：`result.json` 为合并明细，`benchmark-manifest.json` 记录实际评分版本，`artifact-index.json` / `artifacts/` 保存经 SHA-256 复核的 14 份真实产物及测试日志。目录未纳入 Git；原始失败记录在 `evals/output/20261129T125517Z-def93c61/`，未覆盖为成功。验收后的诊断/许可补充不改变题意与测试断言。

## 离线测试与重新导入

```bash
uv run --frozen --directory evals python -m pytest tests/test_benchmarks.py -q
```

默认 pytest 只收集 evals/tests，不误收集本目录中的第三方测试。离线验证使用临时目录、官方参考解与错误解，不连接用户 OMT、模型或 Dataset。

重新导入需先自行取得对应 commit 的上游 Git 仓库与两个原始发布包，然后显式传本地路径：

```bash
uv run --frozen --directory evals python benchmarks/import_sources.py \
  --terminal-source /path/to/terminal-bench-2 \
  --evalplus-source /path/to/evalplus \
  --humaneval-archive /path/to/HumanEvalPlus.jsonl.gz \
  --mbpp-archive /path/to/MbppPlus.jsonl.gz
```

导入器不联网、不调用模型，固定 commit、选题和两个发布包 SHA-256，输出应字节一致；不会自动接受新版上游。`.gitattributes` 禁止对 benchmark 目录自动转换行尾，并仅为第三方题目快照保留其原有空白，避免 Git 的 CRLF/LF 转换破坏资源校验；不要直接格式化这些固定资源。权威接入说明见 [评测文档](evals.md)。
