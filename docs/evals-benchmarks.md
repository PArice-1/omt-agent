# OMT Agent 可接入 Benchmark 调研

> 本文保留选型时的调查记录；确认的 14 题已经接入，当前实现和命令见 [Benchmark 接入说明](evals-benchmark-integration.md)。

## 范围与结论

这是选型调研，不是实现或测试结果。本轮只查阅官方仓库、任务说明、测试源码和数据卡信息；不新增任务或 grader，不安装依赖、不启动 benchmark、不请求 OMT、不注册 LangSmith Dataset。

按当前「单容器、Agent 实际写文件、evaluator 检查同一目录产物」的目标，推荐顺序是：

1. **Terminal-Bench 2.0 的轻量任务子集**：最贴近完整 Agent 的文件、终端和多步操作。
2. **EvalPlus：HumanEval+ / MBPP+**：建立稳定、便宜的函数编程回归基线。
3. **BigCodeBench-Instruct**：增加实际 Python 库调用和较复杂编程任务。
4. **BIRD Mini-Dev 的原始 SELECT-only SQLite 子集**：需要数据库分析能力时再加入。
5. **SWE-bench Lite / Verified**：有价值，但环境成本与当前单镜像工作台差异较大，暂不作为第一批。

建议第一批先做 **4 道 Terminal-Bench + 10 道 EvalPlus，共 14 道**；BigCodeBench 的 10 道依赖受控题作为第二批。数量是接入建议，不是已经完成选题和转换。

## 候选对比

| Benchmark | 官方规模/版本范围 | 实际测什么 | 可复用的客观 grader | 对当前工作台的适配成本（调研判断） |
| --- | --- | --- | --- | --- |
| [Terminal-Bench 2.0](https://github.com/harbor-framework/terminal-bench-2) | 查阅版本含 89 个 task.toml | 终端操作、文件处理、实现/修复程序、数据任务 | 每题 tests、参考解法和环境说明 | 所选轻量题中等；全量高，不能只转换 JSON |
| [EvalPlus](https://github.com/evalplus/evalplus) | [HumanEval+ 164 题](https://huggingface.co/datasets/evalplus/humanevalplus)；[MBPP+ 378 题](https://huggingface.co/datasets/evalplus/mbppplus)，应固定数据版本 | Python 函数逻辑、边界与健壮性 | 官方扩展测试输入、参考实现、执行评价器 | 相对低；仍需文件输出适配和执行环境验证 |
| [BigCodeBench](https://github.com/bigcode-project/bigcodebench) | 1,140 题；Hard 子集 148 题；优先 Instruct | 自然语言需求到实用函数实现、多库调用 | 每题 unittest.TestCase 与 entry_point | 中等；需要筛选并安装题目依赖 |
| [BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) | 原始 500 道、11 个数据库；不要与扩展 V2 混用 | 查看数据库、理解业务、生成可执行 SQL | 官方执行结果评价 EX | 中等；需数据准备、只读数据库和 SQL 超时 |
| [SWE-bench](https://github.com/SWE-bench/SWE-bench) | Lite 300 题；Verified 500 题 | 在真实仓库修复 GitHub issue | 官方补丁/测试执行与判分 harness | 高；仓库版本、逐题依赖和 Docker 环境不能省略 |

规模来源：Terminal-Bench 查阅版本的任务目录；EvalPlus 官方数据卡与 README；BigCodeBench README；BIRD README；SWE-bench [数据集说明](https://github.com/SWE-bench/SWE-bench/blob/main/docs/guides/datasets.md)。规模不等于建议直接全量执行。

## 1. Terminal-Bench：第一优先级

官方任务结构包含 instruction.md、environment/Dockerfile、tests 和 solution。官方默认通过 Harbor 管理容器并运行，不是要求调用它内置的其他 Agent。对于 OMT，可以复用题目、输入文件和测试，但继续通过 OMT 自己的 API 做题。

来源：[官方说明](https://github.com/harbor-framework/terminal-bench-2#readme)。

### 已查看源码的四道候选

| 原始任务 | 交给 OMT 的任务 | 真正的产物/行为验收 | 依赖和特殊适配 |
| --- | --- | --- | --- |
| [regex-log](https://github.com/harbor-framework/terminal-bench-2/tree/main/regex-log) | 写正则，从包含合法 IPv4 的行提取最后一个合法日期 | 读取 regex.txt，按原测试使用 Python re.findall，检查日期列表及干扰文本 | 主要是 Python 标准库；改写原 /app/regex.txt 路径 |
| [log-summary-date-ranges](https://github.com/harbor-framework/terminal-bench-2/tree/main/log-summary-date-ranges) | 读取多份日志，按日期范围统计 ERROR/WARNING/INFO | 检查 summary.csv 的表头、15 行顺序和精确计数 | 先用官方确定性生成器准备日志；参考日固定为 2025-08-12，不能用实际系统日期 |
| [cancel-async-tasks](https://github.com/harbor-framework/terminal-bench-2/tree/main/cancel-async-tasks) | 创建 run.py，实现受并发限制且可取消的 run_tasks | 实际启动子进程，检查并发上限、正常结束和 SIGINT 后 cleanup | 官方环境 Python 3.13；当前 Python 3.12 的兼容性尚未试跑；原测试包含至少 6 秒的串行场景，不能套用斐波那契的 5 秒验证上限 |
| [multi-source-data-merger](https://github.com/harbor-framework/terminal-bench-2/tree/main/multi-source-data-merger) | 合并 JSON/CSV/Parquet 用户数据，处理字段映射和来源优先级 | 检查 merged_users.parquet 和 conflicts.json 的实际内容 | 官方环境固定 pandas==2.2.3、pyarrow==17.0.0；需复制原始 fixtures，重定位 /data 和 /app |

以上任务说明、Dockerfile 和 test_outputs.py 均已查阅。多源合并的三份输入文件也已在官方 Git 树确认存在，但未在当前工作台加载或执行。

### 必须明确的限制

- 不能把官方题目中的 /app 当成本项目源码目录直接写入；应将题目路径和对应测试一起适配到每次 trial 的目录。
- 部分题目的初始输入由 Dockerfile 复制或生成。当前 fresh_workspace 只提供空目录，还不具备自动准备 fixture 的能力。
- 首批只选不需要 GPU、系统服务、特殊内核能力或额外任务容器的题；不能据此承诺全部 89 题都兼容当前单镜像。
- 原题现成测试不是绝对完整的规格证明。例如多源合并的 conflict 测试检查部分内容，不能仅据测试文件名声称覆盖所有可能冲突。
- 改变路径、Python 版本或环境后的结果应标为 **Terminal-Bench adapted subset**，不是官方完整榜单成绩。

## 2. EvalPlus：低成本编程基线

官方框架在 HumanEval/MBPP 基础上扩展测试，README 分别描述约 80 倍和 35 倍测试量。MBPP+ 曾剔除问题题目，从 399 变为 378，所以必须锁定版本。

来源：[EvalPlus README](https://github.com/evalplus/evalplus#readme)、[HumanEval 数据接口](https://github.com/evalplus/evalplus/blob/master/evalplus/data/humaneval.py)、[MBPP 数据接口](https://github.com/evalplus/evalplus/blob/master/evalplus/data/mbpp.py)。

转换思路：

- 原题 prompt / 函数签名作为 instruction 的核心，额外要求写入 solution.py，而不是只在最终回答中贴代码。
- 沿用官方 entry_point、base_input、plus_input 和参考判定语义；不要自己只编几个简单 assert 代替扩展测试。
- grader 必须读取真实 solution.py，缺文件为失败；不会从回答中提取代码后替 Agent 创建缺失文件。
- 仅复用测试执行部分，不使用 EvalPlus 自己的模型生成后端，否则测到的不是 OMT。
- 第一批建议 HumanEval+ 5 道、MBPP+ 5 道，覆盖字符串、列表、数值和边界；具体 ID 在获得接入许可、核对数据后固定，不能看完模型结果再挑题。

局限：这类题更偏函数逻辑，单独使用不能充分衡量 Agent 的文件搜索、环境排错和多步任务能力。公开题也可能被模型训练见过，适合作回归基线，不作为唯一泛化能力证据。

## 3. BigCodeBench-Instruct：更接近实用编程

官方将题目分为 Complete 和 Instruct，后者是自然语言指令。数据接口明确提供 task_id、instruct_prompt、canonical_solution、test 和 entry_point；test 是 unittest.TestCase。

来源：[官方 README](https://github.com/bigcode-project/bigcodebench#readme)、[数据接口](https://github.com/bigcode-project/bigcodebench/blob/main/bigcodebench/data/bigcodebench.py)。查阅代码的默认数据版本是 v0.1.4。

转换时让 OMT 按 instruct_prompt 在任务目录写 solution.py，grader 在独立子进程加载函数并运行原 unittest，而不是比较代码字符串或依赖 LLM 判断正确性。

建议第二批选择 10 道依赖可控、无需实时外网和额外服务的题。筛选依据应是依赖/资源与任务类型，不是根据 OMT 能否通过。当前未下载数据集核对逐题依赖，因此还不能给出保证可运行的 10 个 ID。

官方支持 local、E2B、Gradio 等执行方式；本工作台不必采用云执行服务或其模型调用层。可先评估复用本地测试部分的最小依赖，不能据此声称当前镜像已满足 requirements。

## 4. BIRD Mini-Dev：可选 SQL 能力

如果期望 OMT 执行实际数据库查询，这是比纯问答更合适的候选。官方原始 Mini-Dev 提供 500 道 SELECT-only 问题和 SQLite 数据库，也有 MySQL/PostgreSQL 路径；第一批只考虑 SQLite。

任务可要求从提供的数据库/schema 得出 query.sql；grader 用只读数据库执行候选与参考 SQL，沿用原 EX 的结果比较规则并设置超时。不能直接比较 SQL 文本，也不能把宽松 Soft-F1 当作严格通过。

已查看 [evaluation_ex.py](https://github.com/bird-bench/mini_dev/blob/main/evaluation/evaluation_ex.py) 中的执行与结果比较入口。原始 EX 存在 set 比较语义，转换前必须明确是否沿用其重复行/顺序语义；自行更改则需标明 adapted，不宣称与原 EX 完全一致。

来源：[官方 README](https://github.com/bird-bench/mini_dev#readme)。当前仓库同时包含扩展 V2 和更新项目，不应混合不同发布集的数量与成绩。数据库下载体积、具体资源和当前环境兼容性尚未实际验证。

## 5. SWE-bench：保留，但暂缓

它能够检验真正的仓库修复能力，且有成熟的可执行判分。但每题需要对应的仓库基线、运行依赖和测试环境，不能只把 issue 文本转换成 instruction。

官方完整评测环境建议 x86_64、至少 120GB 空闲存储、16GB RAM 和 8 CPU 核；这不是少量题的精确最低要求，但足以说明它不适合当作轻量函数题直接接入。

来源：[SWE-bench README](https://github.com/SWE-bench/SWE-bench#readme)、[Docker 评测说明](https://github.com/SWE-bench/SWE-bench/blob/main/docs/guides/evaluation.md)。若坚持单容器/单镜像，优先其他 benchmark；若之后允许按题容器化，再考虑保留原 harness 而不是重写全部验收。

## 许可证与来源保留

以下是官方许可标示的调研记录，不替代逐文件/第三方数据许可审查：

| 项目 | 已查到的许可 | 转换时需注意 |
| --- | --- | --- |
| Terminal-Bench 2.0 | 仓库 [Apache-2.0](https://github.com/harbor-framework/terminal-bench-2/blob/main/LICENSE) | 保留作者、许可及源文件中的 canary；额外数据/软件仍单独核对 |
| EvalPlus | 仓库 Apache-2.0；evalplus/eval/ 另有 MIT 声明；增强数据卡曾标 Apache-2.0 | 不用增强框架标记覆盖基础数据：[HumanEval MIT](https://github.com/openai/human-eval/blob/master/LICENSE)、[MBPP CC BY 4.0](https://huggingface.co/datasets/google-research-datasets/mbpp/blob/main/README.md) 另行保留署名及许可 |
| BigCodeBench | 仓库及官方数据卡标 Apache-2.0 | 保留 [LICENSE](https://github.com/bigcode-project/bigcodebench/blob/main/LICENSE)，核对测试文件和使用库的第三方许可 |
| BIRD Mini-Dev | README 标 CC BY-SA 4.0 | 署名、衍生数据共享方式需按该许可核对，不能默认当 Apache-2.0 数据再分发 |
| SWE-bench | 仓库 MIT | 被测第三方仓库仍保持自身许可证，不能用 harness 的 MIT 覆盖它们 |

Hugging Face 数据卡部分通过搜索服务的官方页面结果核对，直接抓取受到网络限制；尚未批量下载题目、数据或执行任何测试。后续获准接入时还需固定数据 revision、核对实际文件许可与依赖。

## 与现有 OMT tasks / graders 的接缝（仅设计）

当前 Task 字段为 id、instruction、expected_output、evaluators、fresh_workspace；没有通用 fixture 或测试执行配置字段。因此接入不能只有 JSON 转换，还需要一个可按任务 ID 找到资源、版本和测试的清单，以及受控的准备/验收流程。

| 当前字段/流程 | 拟转换内容 |
| --- | --- |
| id | 带 benchmark/版本的稳定 ID，另外保留上游原 ID 与 revision |
| instruction | 原始题意与函数签名/操作要求，加任务目录和产物位置约定；不夹带参考实现或隐藏测试答案 |
| expected_output | 可读的成功条件；参考实现和测试留在评价资源中，而非当作做题提示 |
| evaluators | 拟增加按 benchmark 复用的测试 grader，不为每道题硬编码一个新 Python 评分函数 |
| fresh_workspace | True；每次执行前复制/生成该题输入，独立保留产物 |
| 评价资源清单 | 保存原题、fixtures、原测试、依赖与超时、上游版本和许可信息；具体格式待实现时确定 |

建议确定性测试作为主要成绩，现有 llm_correctness 仅作可选解释性反馈，不替代执行验证。基线测试应失败、官方参考解应通过，才能用来评分 OMT；环境/依赖故障应缺分并报错，不当作模型答错。

同容器共享文件系统不是隐藏测试的安全隔离。把测试留在任务目录之外只是降低误读，不保证 Agent 无法访问；若要严格抗作弊或发布正式榜单，需要更强的隔离设计。

## 待用户选择后再做的事情

1. 确认首批 benchmark、题数、允许增加的 Python 依赖和运行预算。
2. 下载固定 revision 的所选题目与必要输入，保留来源和许可；预先固定题目清单。
3. 转换 tasks，补齐 fixture 准备和可复用 grader，而非手写每题验收。
4. 先验证官方参考解、空目录和错误解，再运行真实 OMT。
5. 分 benchmark 报告通过率、缺分/环境错误与耗时，并保存任务产物；不把改编子集标成官方全量分数。

如果选择建议的 14 题并各做一次，是 14 次做题会话；全部开启 OMT 评委再增加 14 次评审会话。Agent 会话内可能有多次模型请求，因此会话数不等于计费请求数。目前未产生这些调用，也未估算无法保证的固定 token 费用。

## 本轮源码快照

仅记录查阅源码的 Git revision，不代表已获取相应完整数据版本：

- Terminal-Bench 2：2fd12b88aafdd04a52c298e3940bcb189f9766d6。
- BigCodeBench：09dd993f46c3fbf3a799465bb96d524edcb0b199。
- EvalPlus：26d6d00bb1fd0fa37f39c99d5290da67891d1c5e。
