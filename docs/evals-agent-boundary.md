# Agent 进阶题集与基础回归集

现有 14 道公开 benchmark 改编题现在统一收纳为 `regress`；新增三道自建进阶题，分别使用独立 suite。进阶题不冒用 HumanEval、MBPP 或 Terminal-Bench 的名称与成绩。

## 目录与选择

```text
evals/tasks/
├── regress/
│   ├── humaneval_plus.json       # 原 5 题，内容和 ID 不变
│   ├── mbpp_plus.json            # 原 5 题，内容和 ID 不变
│   └── terminal_bench.json       # 原 4 题，内容和 ID 不变
├── repo_repair/task.json         # 陌生工程中的跨文件修复
├── resumable_import/task.json    # 可恢复、可重放的数据导入
├── async_lifecycle/task.json     # 并发调度、重复取消与清理
├── coding/                      # 原有专项文件任务，保留
└── smoke/                       # 原有连通性检查，保留
```

加载器仍按 `tasks/` 的直接子目录识别 suite，按各目录中的 JSON 文件加载任务。`regress` 是一个可直接运行的题集，不是放置嵌套 suite 的归档目录；不会重复发现旧的三个题集。

材料、参考实现、客观验收和固定哈希放在 [`evals/challenges/`](../evals/challenges/)。每题用版本化 `challenge` 键绑定材料和题意，并要求 `fresh_workspace: true`。`challenge` 与上游题目的 `benchmark` 键互斥。

## 第一题：陌生仓库跨文件修复

任务定义：[`repo_repair/task.json`](../evals/tasks/repo_repair/task.json)。完整公开契约和初始工程见 [任务 README](../evals/challenges/repo_repair_v1/fixture/README.md)。

Agent 得到一个存在缺陷的 SQLite 账本工程，包含公开导出、金额解析、存储和服务模块，以及不可修改的公开基线测试。用户报障是重复提交、重启后余额不一致、金额精度问题和失败转账的半笔状态；不在指令里直接给出具体修复代码。

需要保留 `Ledger(path)`、`apply()`、`balance()` 和 `transfer()`，保证：

- 金额严格校验且精确到分，不靠二进制浮点累计；非法参数没有写入副作用。
- 全局事件 ID 在入账和转账间去重；相同规范化事件重放无副作用，不同内容必须报冲突。
- 转账的扣款、入账和事件记录原子提交，余额不足回滚，失败事件 ID 可在满足条件后重试。
- 新实例以及并行进程访问同一个数据库时，不重复记账或丢失更新。

[验收](../evals/challenges/repo_repair_v1/verify.py)包含六项：公开基线、精确累计与重开、重放与冲突、转账回滚与重试、参数校验的无副作用、四个真实进程的同事件去重。验收只通过账本公开接口读取余额，不依赖候选内部表结构。

这是一个小型陌生工程修复场景，不等于大型真实仓库维护。没有要求特定内部算法，也不按改动文件数量给分。

## 第二题：可恢复的数据导入

任务定义：[`resumable_import/task.json`](../evals/tasks/resumable_import/task.json)。完整命令和数据契约见 [任务 README](../evals/challenges/resumable_import_v1/fixture/README.md)。

Agent 编写 `importer.py`，提供导入和导出子命令。输入为可能包含坏行、重复和冲突事件的 JSONL；根据 `(revision, event_id)` 选择用户的最新状态，规范化姓名和邮箱，并持久化去重记录、拒绝记录及每个来源的进度。

故障注入参数 `--fail-after N` 的单位为本次新提交的物理行，N 必须是正整数。第 N 行原子提交后退出码为 75；后续新进程必须从已提交游标继续。正常返回 0，参数或已提交前缀发生变化时返回 2。

[验收](../evals/challenges/resumable_import_v1/verify.py)包含四项：

1. 中断后立即导出检查已提交状态，再重启、完成导入并重放旧批次。
2. 允许不改变已提交前缀的追加，但分别拒绝同长度改写和截断；拒绝后导出不变。
3. 换用新用户和事件，颠倒顺序、跨来源重放，检查规范化去重和同版本字典序裁决。
4. 独立验证字段错误、JSON 坏行和全坏批次，确认坏行同样持久化推进，不重复产生拒绝记录。

验收通过多次新进程调用公开 CLI，再读取公开导出 JSON，不读取候选内部数据库。测试不是只检查固定样例结果文件。

当前故障注入发生在行事务提交后，**不是随机在任意数据库指令之间强杀进程**；也没有覆盖并发导入同一数据库、大文件内存压力或存储设备损坏。这些仍是后续可扩展的边界。

## 第三题：并发执行、取消与清理

任务定义：[`async_lifecycle/task.json`](../evals/tasks/async_lifecycle/task.json)。完整异常优先级契约见 [任务 README](../evals/challenges/async_lifecycle_v1/fixture/README.md)。

Agent 实现 `scheduler.py` 中的 `async run_tasks(tasks, max_concurrent) -> list`。工厂至多执行一次，正常结果按输入顺序返回；失败后停止队列、取消在途任务并等待清理。父协程重复取消不能中断清理，也不能影响调用者的无关任务。

[验收](../evals/challenges/async_lifecycle_v1/verify.py)包含七项：

- 多组任务数和并发上限的结果顺序、实际并发峰值与调用次数。
- 非法容量在工厂副作用之前拒绝，空队列正确返回。
- 普通任务异常后停止排队，完成在途任务的异步清理，保留原异常。
- 在清理已经开始的事件屏障处再次取消父任务，检查没有提前返回或遗留任务。
- 原任务异常与清理异常均保留，不能互相覆盖。
- 外部取消与清理异常通过异常组同时传播。
- 同步工厂抛异常也受同样的任务生命周期管理。

取消场景使用 `Task.cancel()` 和事件同步；不是靠猜测睡眠时长来触发。这里不测试重复 OS 信号，也不要求强制终止恶意吞掉取消的协程；基础回归集中仍保留真实 SIGINT 的单次中断验收。

## 共同执行与判分

1. 从固定清单核对题意及全部材料的 SHA-256；错配在调用模型前拒绝。
2. 每个 trial 创建新目录，只复制初始工程、说明或输入，不安装参考实现。
3. 给 Agent 明确目录、解释器和题意，要求遵守任务 README 的接口及副作用约定。
4. 检查不可变材料哈希和要求的产物文件；不相信最终回答的完成声明。
5. 保存候选产物快照，在临时副本中逐项执行验收，写 `verification.json` 和 `verification.log`。
6. 全部逐项检查通过记 1，否则记 0；本地反馈同时保留逐项布尔结果。固定资源或验证框架故障记缺分，不伪装成候选答错。

验证子进程不继承模型凭据，整体每题上限 90 秒，超时回收本次验证进程组。该上限只约束评分过程，不是 Agent 做题总预算；未新增 Token 或模型调用次数的硬限制和指标采集。

这是可信测试工作台，**不是安全沙箱**：同容器 Agent 仍可能访问其他路径。评价代码与参考实现不复制到 trial，但不能宣称其在权限上绝对不可见。新题是否确实更有区分度，需要后续真实试跑验证，不能仅根据描述宣布已经摸到能力边界。

## 运行与旧配置迁移

新增了 Python 准备和评分代码，首次 Docker 运行必须使用 `--build`；之后可省略。不要在已有评测运行时重建容器。

```bash
# 首轮只跑三道进阶题，各一次、并发一；仍会调用真实模型并可能计费。
./scripts/evals/run.sh --build --local \
  --suite repo_repair --suite resumable_import --suite async_lifecycle \
  --trials 1 --max-concurrency 1 --timeout 900

# 14 道基础回归题统一选择 regress，不再指定原来的三个 suite。
./scripts/evals/run.sh --local --suite regress \
  --trials 1 --max-concurrency 1 --timeout 900
```

原 `humaneval_plus`、`mbpp_plus` 和 `terminal_bench` 本地 suite 已移除。如果初始化记录仍保存这些名字，运行时显式传 `--suite regress` 或新的 suite；不会自动修改用户选择记录。

云端模式需要显式注册新的 `omt-regress`、`omt-repo_repair`、`omt-resumable_import` 和 `omt-async_lifecycle` Dataset。可运行 `setup.sh` 并选择相应 suite；不要在旧镜像上用 `--no-build` 注册新题。旧 Dataset、Experiment 和报告全部保留，不自动删除、覆盖或搬迁。旧三个 Dataset 的历史成绩仍按旧题集解释，新回归实验属于合并后的独立 Dataset。

## 离线验收

```bash
uv run --frozen --no-sync --directory evals python -m pytest tests -q
```

测试使用临时文件和替身 Agent/云端存储，通过实际准备、注册、本地及真实 SDK runner、独立验收和报告链路，要求参考实现全过、初始工程或缺答案不过。另有针对性缺陷候选，验证冲突吞掉、允许透支、忽略故障注入、漏检输入前缀、异步结果丢失和清理被重复取消打断时不能通过。

`install_reference()` 仅供这类离线验收，不由真实做题或评分流程调用。默认测试不请求模型、不访问真实 LangSmith、不改变用户运行状态。详细测试组织见 [脚本测试说明](tests/scripts.md)。
