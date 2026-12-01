# OMT 当前架构

本文中的模块级命令在仓库的 `backend/` 目录执行；根目录命令见 [开发说明](../development.md).

## 1. 总览

CLI 与支持 JSON/SSE 的 FastAPI 是平级的应用入口，共用 SessionManager、依赖组装和 SQLite 检查点。LangChain/LangGraph 负责模型与工具循环，OMT 负责模型连接、会话编排、完整历史校验，以及各入口的展示或响应投影。

```text
omt / python -m omt.cli                 omt-api
  → CLI/TUI 输入与展示                    → FastAPI lifespan + routes
  → bootstrap.open_session_runtime        → api.runtime.ApiRuntime
                                         （无配置可启动、预览/确认、请求借用保护）
                    → bootstrap.open_session_runtime
                    → SessionRuntime（进程级可切换模型）
                    → 工具/MCP、Store、AsyncSqliteSaver
                    → 当前 SessionManager
                       ├─ SessionStore：索引与目录归属
                       ├─ Checkpointer：每次读取最新历史
                       └─ Conversation：执行、终态校验、正文/reasoning/工具事件
                            → Agent → 模型 / 工具

HTTP 事件 → api.streaming.RunStream → 有界缓冲 → SSE 响应
```

core 是与入口无关的共用核心，不限定于编码场景。核心不导入 CLI 或 API，不维护全局“当前会话”，不直接打印终端。CLI 当前选择只是入口局部状态；所有会话登记、查询、恢复和执行均通过 Manager，不再直接编排 Store 或 Conversation。

### 代码地图

| 模块 | 职责 | 不承担的工作 |
| --- | --- | --- |
| [cli/app.py](../../backend/src/omt/cli/app.py) | 默认 TUI / --plain 路由；保留逐行交互生命周期、延迟会话和 Manager 调用 | 检查点加载、并发和中断上下文 |
| [cli/login.py](../../backend/src/omt/cli/login.py) | 逐行 /login 选择、隐藏首次 Key、厂商登录状态与模型列表展示 | JSON 读写、厂商协议、运行模型切换 |
| [core/model_configuration.py](../../backend/src/omt/core/model_configuration.py) | 类型化 API 登录、凭据复用、完整目录与缓存、默认选择持久化及只读 list_configured_models 快捷列表 | 终端提示、会话编排、聊天请求、数据库初始化 |
| [cli/commands.py](../../backend/src/omt/cli/commands.py) | 逐行 /resume、退出、编号映射和当前选择 | 模型执行、直接读写 Store |
| [cli/terminal/](../../backend/src/omt/cli/terminal) | Textual TUI 生命周期、弹窗、控件、completion.py 指令提示；tui.tcss 独立样式，plain.py 保留旧输入/渲染，__init__.py 重导出旧接口 | 配置/历史存储、厂商协议、HTTP 响应 |
| [api/](../../backend/src/omt/api) | lifespan；runtime.py 负责配置预览/运行设置，streaming.py 负责有界 SSE 和清理，schemas.py 投影安全字段；当前免认证 | CLI 命令、模型/工具执行循环、后台任务台账 |
| [core/bootstrap.py](../../backend/src/omt/core/bootstrap.py) | 提示词/模型配置和依赖组装；SessionRuntime 持有当前 Manager 并协调模型/推理强度重建 | 输入循环、HTTP 传输 |
| [core/configuration.py](../../backend/src/omt/core/configuration.py) | 共用会话选项、类型化 MCP 连接配置；入口各自继承并指定前缀 | HTTP 令牌、读取模型认证 |
| [core/session_manager.py](../../backend/src/omt/core/session_manager.py) | 按 ID 操作、目录归属、最新历史、互斥/容量、失败和关闭清理 | 跨进程锁、回滚、全局当前会话 |
| [core/conversation.py](../../backend/src/omt/core/conversation.py) | 初始提示词/Skills、一轮同步/异步执行、历史加载和终态校验、过程事件 | 索引、模型配置、终端显示 |
| [core/usage.py](../../backend/src/omt/core/usage.py) | 从模型用量/历史重建会话累计及最近上下文快照，缺失保留未知 | 服务商计费账本、联网查询容量、下一次请求预估 |
| [core/events.py](../../backend/src/omt/core/events.py) | RunEvent 数据与 EventHandler 类型 | 渲染、SSE、持久化 |
| [core/store.py](../../backend/src/omt/core/store.py) | 已有索引读写；显式初始化缺失数据库 | 消息、隐式建表、已有库迁移、检查点恢复 |
| [core/settings.py](../../backend/src/omt/core/settings.py) | 模型配置、认证与目录读取及校验 | 会话编排、OAuth |
| [ai/model.py](../../backend/src/omt/ai/model.py)、[models_manager.py](../../backend/src/omt/ai/models_manager.py)、[litellm_backend.py](../../backend/src/omt/ai/litellm_backend.py) | 厂商配置表、统一 LiteLLM 模型构造与目录入口 | 配置持久化、历史、展示和厂商 HTTP 协议 |
| [agent/agent.py](../../backend/src/omt/agent/agent.py) | create_agent 与同步/异步调用、v3 流包装 | CLI、拼接历史、手动执行工具 |
| [middlewares_manager.py](../../backend/src/omt/core/middlewares_manager.py)、[middlewares/](../../backend/src/omt/core/middlewares/) | load_middlewares 统一组装各文件中的策略；ToolErrorMiddleware 复用预置 ToolRetryMiddleware，处理工具参数校验和执行异常 | 权限审批、幂等保证、副作用回滚 |
| [core/prompts/](../../backend/src/omt/core/prompts)、[skills.py](../../backend/src/omt/core/skills.py) | 包内基础规则、可信目录的 Skill 元数据发现 | 沙箱、自动执行 Skill 脚本 |
| [tools_manager.py](../../backend/src/omt/core/tools_manager.py)、[tools/](../../backend/src/omt/core/tools) | 静态工具注册、文件和 Bash | 权限审批、事务回滚 |

兼容性：核心包由 `omt.coding_agent` 更名为 `omt.core`，不保留旧包的兼容导入；命令 omt、HTTP 路由、JSON 字段、配置环境变量及用户数据目录不变。此前 CLI 拆分已移除旧 session/runtime 模块和 CreateAgentSession；同步入口使用 cli.app.main()，默认启动 TUI；--plain 和异步 cli.app.run_cli() 保留逐行模式，嵌入 TUI 使用 OmtApp.run_async()，低层会话对象使用 core.conversation.Conversation。load_history() 不自动展示，核心默认静默；需要显示的调用方显式安装 CLI 渲染。

## 2. 入口与共用组装

```bash
# 人工启动：会读取配置，提交消息可能计费并执行工具；不是离线测试。
uv run omt
uv run python -m omt.cli
uv run omt-api
```

omt 和模块入口均调用 omt.cli.app:main；默认或 --tui 调用 OmtApp.run()，--plain 在最外层调用一次 asyncio.run(run_cli())，不嵌套事件循环。两种界面均先调用 core.model_configuration.check_model_configuration：配置缺失、不完整或无效时仍进入命令循环，提示 /login，不打开 Manager、MCP 或数据库。完成 /login 并补齐默认配置后，通过 core.store.initialize_session_database 显式初始化缺失库，再加载运行环境。已有完整配置的正常启动仍按下述预建库契约校验。CLI 自定义工厂绕过初始检查。HTTP 无配置仍启动配置入口：预览不写文件，确认后保存并初始化缺失库；已有完整配置的正常启动不隐式建库。配置/数据库初始化失败保留 HTTP 配置入口，不回显原始异常。omt-api 指向 omt.api.app:main，默认监听 127.0.0.1:8000，单 worker。当前本机分支的 HTTP 业务统一挂载在固定前缀 `/api/omt` 下，无需访问令牌；SSE 网络信封不携带版本字段。health 保持 `/health`，公开且不调用模型；Swagger/OpenAPI 文档也已开放。

CLI 和 HTTP 默认都通过 `bootstrap.open_session_runtime(options)`，由 SessionRuntime 持有可替换的 Manager。HTTP 外层 ApiRuntime 管理未配置/未就绪状态、限时限量的内存配置预览和请求借用计数；只在显式确认首次配置后调用 initialize_session_database。两者共用配置解析、预建索引校验、提示词、模型与 Agent 组装：
1. 确认配置工作目录是实际 cwd，且数据库文件和 sessions 表预先存在；不会 chdir、建索引表或迁移。
2. 读取包内基础提示词，再解析模型设置/认证/目录，组装模型、内置工具和选定的 MCP。MCP 按服务独立并发发现；初始化或发现失败只记录不含异常原文的警告并跳过该服务，不阻止 CLI/API 运行环境启动，也不影响其他可用工具。取消仍正常传播；MCP 配置格式校验及模型、数据库错误不在此降级范围。
3. 持有一个 AsyncSqliteSaver，创建 Store 与 Manager。
4. 退出先关闭当前 Manager，取消并等待活跃历史/运行操作，再关闭 Saver 连接。

共用 SessionRuntime 提供只读 `manager`/`thinking`/`changing` 和异步 `set_thinking_level(level)`、`set_model(provider, model_name)`。前者结合当前连接快照与模型能力解析等级；后者显式重读所选模型定义和认证，保留请求思考等级，当前模型不提供该等级时实际按 none。两者共用重建链：初始化 Model、创建 Agent，再调用旧 Manager.rebuild(agent) 创建继任 Manager；全部成功后才发布新 Manager、设置和目录快照。构建失败/取消保持旧实例及状态；不请求模型试运行，Runtime 自身不写配置。MCP 工具复用启动发现结果，整个生命周期复用同一个 Saver。HTTP 的模型/思考设置也是进程级且不持久化；与 CLI 一样重建时保留完整及中断上下文。HTTP 主动提交不可选等级时拒绝，切模型继承旧等级时允许回退。ApiRuntime 在切换前检查会话忙碌及请求借用计数，切换期间拒绝新会话操作，防止请求尚未进入 Manager 占位就被交接。HTTP 只提供 create_app(runtime_factory=...) 一个注入入口，工厂返回 SessionRuntime 的异步上下文；会话操作始终使用其中的当前 Manager，不再提供绕过 Runtime 的固定 Manager 模式。

`run_cli(manager_factory=...)` 和 `OmtApp(runtime_factory=...)` 可注入固定 Manager，此时不读取额外模型配置，不支持运行中切换；也可注入提供 SessionRuntime 的异步工厂。调用方应每次通过 runtime.manager 取得最新实例，不再使用切换前的引用。

SessionSettings 共享 db_path、workspace_path、max_concurrent_runs、skill_roots、mcp_servers。ApiSettings 使用 OMT_API_，CliSettings 使用 OMT_CLI_；两者默认会话库均为 ~/.omt/agent/state/omt.sqlite，skill_roots 为 ~/.agents/skills。共用 SessionSettings 的 skill_roots=None 才回退到用户/项目默认目录。CLI/API 继承共用的空 MCP 默认值，分别通过 OMT_CLI_MCP_SERVERS / OMT_API_MCP_SERVERS 显式启用；不导入 knowledge_base，也不写死插件位置。接入示例及 Qdrant 进程锁限制见 [插件接入](../knowledge_base/plugin.md)。模型三份 JSON 的位置和 HTTP 当前免认证行为保持不变。

### 默认 TUI 交互

- `terminal/tui.py` 的 OmtApp 持有当前会话选择、AsyncExitStack 和串行 Textual worker；所有会话/历史/执行仍调用 SessionManager，运行配置仍由 SessionRuntime 维护，不引入第二套核心状态。退出取消并等待 worker，再关闭 Runtime/Manager/Saver。
- `screens.py` 仅负责厂商/隐藏 Key/模型和通用选择弹窗；登录调用 core 的 prepare/save，不读写 JSON。无配置只提示，不弹向导、不初始化库。选择模型保存后才初始化缺失库并加载 Runtime，第一条普通消息才登记会话。
- 主视图移除 Header/Footer/工具栏大按钮，以紧凑对话、底部伸缩输入框和单行状态为主；样式放在 `tui.tcss`，使用 Textual 主题及现有组件，不改变 core。
- F2 登录/换模型，F3 用稳定 ID 选择恢复，F4 推理等级，Ctrl-N 新对话；Enter 发送、Ctrl-J 换行。Esc 优先收起指令提示，否则取消操作或弹窗；Ctrl-Q/Ctrl-C 退出并等待清理。普通输入复用 validate_message；`/help` 提供操作指南。
- `completion.py` 的命令元数据/筛选及 CommandMenu 只负责提示，Composer 保持编辑焦点，↑↓/Tab/Enter 选择、补全/执行，仍由 OmtApp 调用 core。`/model` 是 TUI 的 `/login` 别名；推理参数只读当前 Runtime.thinking.available_levels，无配置/网络副作用。多行和非法参数不自动改写。
- 输入框下方新增用量行，启动即由 Runtime 的 LiteLLM 本地容量显示 `0 token 0%/272k`；每次模型结束更新会话累计消耗与最近请求的上下文已使用比例。新建归零，恢复从检查点 usage 重建，切模型只重算容量/比例。未知容量或缺失统计明确展示，不虚报精确零；plain 使用 PromptSession.bottom_toolbar，规则一致。
- Composer 对已接纳普通输入保留最多 50 条内存历史及未发送草稿，不记录命令或密码、不写 SQLite；首/末行方向键回看，其他光标/选择编辑照常。输入框按软换行后的实际高度在 1～6 行间伸缩；收起菜单或尺寸变化不会丢失文本。
- TUI `/resume` 打开选择面板，不保留逐行的编号或裸词别名；未知斜杠命令提示而非执行。命令兼容差异见[使用说明](cli.md#默认-tui)，不影响 SQLite、JSON 或 Manager 接口。
- RunEvent 回调只同步投递 Textual Message；UI 异步增量渲染 Markdown/折叠工具输出，不在 core 依赖或调用 Textual。工具屏幕缓冲最多保留末尾 16000 字符，数据库历史不裁剪；向上回看不强制滚到底部。
- 成功恢复才更新当前选择并重绘历史，过滤系统消息；切换模型保留会话。取消/退出保留中断上下文，但不回滚副作用；界面安全提示不展示底层异常原文。

### 逐行 CLI 交互（--plain / run_cli）

- PromptSession 异步读取；校验与 Manager 共用 validate_message：1～32000 字符，非全空白、无 NUL，保留合法输入原文。
- /login 随时列出厂商及登录状态，仅需认证且未登录时收集 Key，Ollama 显示无需 Key 并直接查询，由 core 复用认证、拉取完整目录并保存所选默认模型。无模型时其他业务输入仅提示登录；命令本身不登记会话、不提交聊天请求。已有 Runtime 时立即切换模型，保留会话和历史；固定 Manager 只保存并提示不能切换。
- /exit、/quit、EOF 退出；命令支持首尾空白及大小写混合。resume 是 /resume 的别名；resume-help 等不同词仍是普通消息。
- 首条普通请求才调用 Manager.create_session，以原文前 10 字符为标题。仅看列表、退出或输入 Ctrl-C 不登记空会话。登记失败不执行模型，下一次输入可重试；首轮开始后即使失败/取消也保留索引。
- /resume 调用 Manager.list_sessions，只显示当前工作目录的记录。0 固定为当前选择；尚未登记时显示“新对话”和启动 UTC 时间。其他编号沿用 Store 修改时间排序，标题折为单行。
- /resume N 只使用最近展示的编号映射，调用 Manager.open_session 复查归属、加载历史并刷新修改时间。成功后才替换 CLI 当前选择、展示历史与警告，并清空旧编号；失败保持旧选择，删除/移出目录的记录使旧映射失效。
- 启动和 /thinking 展示请求等级、实际 effort 与可选等级（始终包含 none）；/thinking <level> 修改当前进程后续轮次使用的强度。不提供该等级时按 none 并提示，不把请求等级误当成实际 effort。命令不登记会话；重建不丢失当前选择、编号和历史，失败会话也可继续。
- 普通请求调用 Manager.run(..., event_handler=terminal.print_event)。最终回答已通过事件输出，入口不再次打印 answer；成功轮次由 Manager 刷新 updated_at。
- 模型/工具执行异常后保留上下文，同一会话可直接输入“继续”或其他新指令；不会自动重发旧输入，也不自动重放旧工具。
- Ctrl-C 在输入与执行阶段均退出整个 CLI。执行时沿用 asyncio.run 默认 SIGINT 取消，Conversation 通过流上下文清理底层执行，Manager 先于 Saver 关闭。main 只捕获 KeyboardInterrupt；外部任务取消向上传播，不伪装成正常退出。同步工具线程、外部进程和已经发生的副作用不保证立即停止或撤销。

CLI 配置和示例见[使用说明](cli.md)，交互证据见[CLI 测试](tests/cli.md)及[/resume 测试](tests/resume.md)。

### 基础规则与 HTTP

load_system_prompt() 使用 importlib.resources 读取包内 prompts/system.md，与 cwd 无关；资源缺失、非 UTF-8 或纯空白在模型初始化前失败。bootstrap 每次生命周期读取一次，Manager 只在空会话首轮传入 Conversation，与 Skills 目录合并成单条 SystemMessage；不要同时传给 Agent.system_prompt。恢复已有消息不替换原系统规则，也不重新扫描 Skills。

HTTP 的 runtime 响应提供零用量/当前模型窗口基线；历史助手消息安全投影单次 `usage` 计数。SSE 的 run.started 对齐所选会话历史，每次模型结束发送 `usage.updated` 累计快照（包含纯工具请求），运行终态附带最近快照。上下文使用最近请求输入加输出，而非累计消耗；缺失/取消不伪造精确统计，不另建数据库或联网请求容量。字段及格式的唯一规则见[API 契约](frontend-api.md#token-消耗与上下文快照)，测试见[用量专项](tests/usage.md)。

HTTP 显式创建即登记，允许空会话；历史响应投影用户/助手/工具正文、可选消息 ID、reasoning 和工具关联，不暴露系统提示词、artifact、完整模型元数据或检查点。JSON 调用默认不绑定过程回调；SSE 通过同一个 Manager.run 安装网络投影回调，不重新编排模型或工具。reasoning 保留在原始检查点消息里，查询时优先标准内容块，旧 DeepSeek 字段只回退、不重复拼接。当前 HTTP 免认证，仅适合可信本机使用；后端及前端代理均不应向不可信网络开放。完整路由、认证现状和错误见[HTTP 使用说明](api.md)。

## 3. 模型连接与配置

### LiteLLM 依赖与目录边界

依赖使用 `langchain-litellm==0.11.1` 与 `litellm>=1.105,<1.106`（当前锁定 1.105.7）；更新版桥接的 LiteLLM/MCP 依赖与当前项目约束冲突，因此先锁定兼容范围。已移除 langchain-deepseek、langchain-ollama。默认在首次导入前设置 `LITELLM_LOCAL_MODEL_COST_MAP=True`，使用包内能力/价格表，避免导入时下载第三方数据；这是进程级默认，用户显式设置不覆盖，升级 SDK 后应重新验证。

目录统一调用 `litellm.get_valid_models(check_provider_endpoint=True, custom_llm_provider=..., api_key=..., api_base=...)`，再去除匹配的 provider 前缀、去空去重排序。SDK 异常或空目录转换为安全错误，OMT 不补发 /models、/api/tags 或官网网页请求。**启用 endpoint 检查不保证所有厂商联网**：DeepSeek 等可返回内置目录，Ollama 等可有 SDK 静态回退；非空不验证凭据、可达性或模型已下载。`ProviderLogin.from_cache` 仍只标记 OMT 自己的本地目录回退，不能用于判断 SDK 数据实时性。旧 HTTP 适配的十秒超时、1 MiB 限额与禁止重定向不再是 OMT 的保证；由 SDK 承担 HTTP 行为。

### 文件位置与缓存

当前 `settings.root` 在模块导入时解析为 `~/.omt`，实际读取：

```text
~/.omt/agent/settings.json
~/.omt/agent/auth.json
~/.omt/agent/model-store.json
```

模型登录分三层：CLI/TUI 只展示厂商、隐藏 Key 和模型选择；`core/model_configuration.py` 负责凭据复用、目录缓存及确认后保存；`ai/models_manager.py` 用 `ModelProvider(initialize, list_models, base_url, requires_api_key)` 声明开放厂商。调用和目录统一交给 `ai/litellm_backend.py`，不维护厂商 HTTP 层。默认开放 anthropic、deepseek、gemini、groq、mistral、moonshot、ollama、openai、openrouter、together_ai、xai，可增删 `_PROVIDER_URLS`。Ollama 免 Key；其他条目要求 API Key。思考能力在 LiteLLM 底座统一解析，不作为 ModelProvider 配置项。

Moonshot 默认连接国内开放平台 https://api.moonshot.cn/v1，Key 必须与站点匹配，不自动跨站重试。旧 model-store.json 中的地址不会在普通启动时自动迁移；重新登录并确认选择后，完整返回目录内的模型地址才按当前注册表更新。

`/login` 每次通过 SDK 查询目录，选定模型前不落盘；确认选择后自动导入全部返回 ID，更新默认选择并按需保存凭据。已有凭据且未替换时查询失败可用本地缓存；Ollama 无 Key 也可回退缓存。新 Key/无缓存且查询失败时安全报错，不在登录表单随意手填未知 ID。保存所选厂商时，只写模型 ID、provider 和默认地址，保留其他元数据及未返回旧条目，删除该厂商所有条目的废弃 `thinkingLevelMap`；其他厂商不改写。Ollama 不写 auth.json，旧兼容 Key 不使用。损坏 JSON、连接字段或不兼容认证仍拒绝覆盖。

上层 Model 构造、登录 DTO/确认步骤、运行切换、会话与 HTTP/SSE 字段不变。内部 ModelProvider 移除 thinking_level_maps，ModelDefinition 移除 thinkingLevelMap；旧 JSON 中该字段作为额外元数据忽略，普通读取不自动迁移文件，下一次保存对应厂商时才清理。load_model_store 与登录目录解析都会给省略 provider 的条目绑定外层厂商，显式错配仍由原有校验拒绝。

逐行 CLI 的 Key 输入临时使用 DummyHistory，结束/取消后清空缓冲并恢复显示；登录期间暂停普通消息校验，退出后恢复。TUI 使用独立密码 Input，不进入聊天输入/历史，获取列表前及弹窗卸载时清空 Key 缓冲。每份变更 JSON 用 0600 临时文件原子替换，没有跨文件事务或跨进程锁；模型选择完成前取消不落盘，I/O 失败后可能需重新 /login。core 读取器仍严格只读，数据库初始化由 store 的显式函数承担，不放进配置保存或查询。首次登录启动运行环境，已有 Runtime 时由对应的逐行/TUI 控制器调用 set_model；选择已持久化但切换失败时保留旧运行模型并提示，二者不构成事务。会话选择、历史及中断检查点不因切换而重置。

仓库内同名的 `agent/` 文件不是当前默认配置来源。切换工作目录或在导入后修改 HOME，不会自动重定位已计算的 `settings.root`。

- `load_settings()` 缓存默认厂商、模型和可选 defaultThinkingLevel；cache_clear() 主动重载。未配置等级按应用 none 回退，显式等级必须是当前模型的可选等级，不再按本地映射改成另一强度。
- `load_auth()` 不缓存；按 provider 保存认证类型及可选的 `SecretStr` Key。加载错误不回显文件原文。
- `load_model_store()` 不缓存，只读取模型 ID、可信 baseUrl 和可选 provider，校验 URL/ID 唯一性。文件是已导入目录与连接信息，不是能力数据库。ModelDefinition.available_thinking_levels 和运行状态共用 SDK 本地能力解析；SDK 数据改变后重新读取/重建即可生效，不必重写 model-store.json。
- 文件采用严格 JSON。旧 thinkingLevelMap（包括旧格式错误值）不再参与能力或连接校验；其他能力/价格字段仍可保留，但不驱动初始化。文件名为 model-store.json。

### 解析与初始化

`bootstrap.build_model(settings)` 要求：

1. provider 已存在于 `models_manager.models` 注册表；当前开放范围见上方配置表。
2. 仅 requires_api_key=True 时，auth.json 必须有对应 api_key 类型且 Key 非空白；Ollama 不读取该文件，也不需要创建空文件。
3. 默认模型与该 provider 的 `models[].id` 精确匹配，不猜别名、不取列表第一项。
4. 模型定义若声明 provider，必须与所选 provider 一致。

思考能力不是初始化前提：本地解析无法确定具体等级时，只保留应用 none 回退项，仍可调用已手动导入的模型，不受 SDK 静态目录限制。默认/未知等级解析为 reasoning_effort="none"；已支持的等级原样使用，不做 high→max 等本地转换。

`bootstrap.resolve_model_parameters` 只读校验目录、凭据和 SDK 本地能力，不构造模型或联网。build_model 再通过原 Model 接缝传 provider、精确 ID、HttpUrl、SecretStr 和 reasoning_effort。显式 definition/credentials 快照继续支持隔离运行，空认证不回退用户文件；可选 reasoning_effort 只覆盖当前构造，不写配置。CLI/API 无 OAuth 或缺 Key 时的环境变量回退。

配置示例（只展示相关字段，目录中仍需设置可信的 `baseUrl`）：

```json
{
  "defaultProvider": "openai",
  "defaultModel": "gpt-5.1",
  "defaultThinkingLevel": "high"
}
```

目录无需再填写思考映射，例如：

```json
{
  "openai": {
    "models": [{"id": "gpt-5.1", "baseUrl": "https://api.openai.com/v1"}]
  }
}
```

### SDK 思考能力

get_model_capabilities(provider, model) 只查 LiteLLM 的 model_cost 元数据，不调用可能联网的 get_model_info。优先匹配厂商前缀键，裸键必须属于同一厂商，避免同名模型串用能力。具体等级复用 SDK 内部 resolve_supported_reasoning_efforts；该依赖集中在统一底座并由固定版本测试保护。

返回值保留三态：明确等级元组、明确不支持的空元组、信息不足的 None；supports_reasoning 与具体等级分开，不把未知当成不支持。展示保留 SDK 顺序（含 minimal、xhigh 等）并将应用 none 放首位，不猜造低中高三档。当模型是 DeepSeek 厂商下的 `deepseek-v4-flash` 或 `deepseek-flash`，且 SDK 确认支持推理但未列档位时，用 [DeepSeek 官方档位](https://api-docs.deepseek.com/guides/thinking_mode/)补齐 `none/low/high/max`。明确的 SDK 档位或“不支持”优先；不读取旧思考映射，不外推到其他模型或厂商。

默认能力表随 LiteLLM 依赖更新，/login 只刷新目录，不使 SDK 未知能力自动变成已知。升级后需重启进程；本轮读取能力不下载远程能力表、不请求模型服务。
`Model(provider, model=..., base_url=..., **kwargs)` 构造时立即经原有 `_init_model()` / `models_provider()` 接缝创建可直接交给 Agent 的 `BaseChatModel`；传给 Agent 的仍是 **`client.model`**。默认实现统一为 `langchain_litellm.ChatLiteLLM`，模型 ID 原样保留，显式传 `custom_llm_provider`、`api_base` 和适用的 Key。地址去掉末尾斜杠，避免 SDK 拼接出双斜杠路径；其他选项放入 model_kwargs，默认桥接重试数为 0。不读取配置、不请求目录、不发送试运行聊天请求。没有 `OMT_AI_BACKEND` 开关、原生后端或旧接口回退。

上层 reasoning_effort 与可选等级字段不变。`none` 是应用默认项；仅在明确支持关闭时发送关闭值，否则省略该参数。LiteLLM 1.105.7 对 DeepSeek Flash 只生成思考开关，因此底座用 SDK 的 `extra_body` 保留 `low/high/max`，`none` 仍由 LiteLLM 转为 `thinking.type=disabled`。HTTP 传输、工具和响应转换仍由 SDK 负责。升级 SDK 时分别验证档位数据和最终请求，再决定是否移除兼容逻辑。

Ollama 在调用侧显式选择 LiteLLM 的 `ollama_chat` 路由，使用原生 /api/chat，而非 OpenAI /v1；目录侧用 `ollama`。注册层丢弃兼容 Key，上层免 Key 登录、保存、重启与切换行为不变。HTTP `/providers` 的 `requires_api_key`、`logged_in` 和全部配置/会话/流字段保持不变；前端仍按 requires_api_key && !logged_in 决定是否收集 Key。工具绑定、同步/异步流、reasoning、工具结果回传与历史恢复通过真实桥接配内存传输验证，见 [统一模型测试](tests/ai-models.md) 和 [Ollama 测试](tests/ollama.md)。

`baseUrl` 是模型请求及适用凭据的目标地址，应只使用可信地址。测试不通过读取真实配置验证连接。

## 4. 会话契约与历史

### 对象与职责

| 对象 | 含义 |
| --- | --- |
| CLI / HTTP | 输入、当前选择、展示或协议适配 |
| SessionManager | 应用层会话服务：按 ID 协调索引、检查点、互斥、运行和关闭；不是 FastAPI middleware |
| Conversation | 顺序执行的一轮/多轮低层会话对象，不感知入口 |
| SessionStore / AsyncSqliteSaver | 元数据 / 完整图状态，默认同一 SQLite 文件，不是同一事务 |

### Manager 的参数与状态

SessionManager(agent, store, *, workspace_path, system_prompt, skill_roots, max_concurrent_runs=1) 要求 Agent 配置 Checkpointer。store 仅保存索引，历史由 Checkpointer 负责；workspace_path 规范化后用于归属过滤，不 chdir，也不是沙箱。system_prompt 是正文，skill_roots 是搜索目录，[] 关闭发现，仅在无检查点时生效。max_concurrent_runs 限制同一实例的 run 操作，不限制图内部工具并发，满载立即拒绝、不排队。

- _running：已接纳且未结束的 run 数；_busy：运行、读取或激活的会话 ID，同会话不可重入。
- _active：关闭时要取消并等待的操作任务；_closed：拒绝新操作的关闭标记。不维护失败会话黑名单。
- 上述状态只属于当前进程与 Manager，不是持久化任务台账、跨进程锁或租约。CLI/API 复用同一实现，不代表分别启动的两个进程受同一把锁保护；不得同时写同一会话。

每次 get_history、open_session 或 run 都从最新检查点装载独立 Conversation，不缓存 Runtime 或全局当前会话。无检查点视为空会话；已有状态保留最新 messages，包括待完成的用户输入、工具请求/结果和部分助手输出；读取不执行图，也不因缺少最终回答而拒绝。

get_history 只读取、不刷新修改时间。open_session 返回 LoadedSession(record, messages, warnings)，校验成功后刷新时间；原始消息由 CLI 决定如何显示，Manager 不改变当前选择。run 返回 RunResult(session_id, run_id, answer, warnings)，run_id 不是可查询后台任务。event_handler 只影响本轮，默认 None。新增可选同步 on_started(run_id)，仅在占位、归属和历史校验成功后、执行模型前通知；接纳前错误不调用它。HTTP 据此在响应头前区分普通错误，接纳后才发送 run.started。只读 busy/running 是本进程快照，不是持久化状态。

`await manager.rebuild(agent)` 只在没有运行/历史/激活操作时允许交接，要求新 Agent 复用同一个 Checkpointer；创建新的 Manager，保留 Store、目录、提示词、Skills 及容量，成功后关闭旧 Manager。历史不手动复制，下一轮仍从检查点读取；不登记或激活会话，不刷新索引时间。忙碌时立即拒绝，不取消现有请求。失败不会封锁会话，新 Manager 仍从同一检查点读取上下文。

运行失败/取消不再封锁读取、激活或下一轮执行；用户显式输入“继续”就是使用已有上下文的一次新执行，不要求人工解除标记。模型、工具或终态错误转换为稳定 SessionError；仅最后更新时间失败仍返回成功，附 session_timestamp_update_failed，避免用户因元数据写入失败重跑有副作用的工具。aclose 拒绝新操作并取消/等待活跃历史与运行任务；调用方再关闭 Saver。

### Conversation 初始化与一轮执行

Conversation(agent, config=None, *, system_prompt="", skill_roots=None, event_handler=None) 接收现成 Agent，不读认证或模型配置。配置复制外层及 configurable 字典；仅当 thread_id 键不存在时生成 UUID。既有值保持不变，其他嵌套配置不深拷贝。

新会话默认按 settings.root/agent/skills、cwd/skills 发现 Skill，项目覆盖用户同名项；显式目录替换默认，[] 关闭。基础提示词与 Skill 元数据目录合并为首条 SystemMessage，均为空时 messages=[]。正文不预加载，诊断经 skills.diagnostic 事件发送，不加入历史。低层直接创建的实例只在初始化时扫描，Manager 恢复已有历史时使用空搜索目录避免重扫。

```text
上一轮完整 messages + HumanMessage
  → Agent 同步/异步 v3 流 → 模型 / 工具
  → 读取最终 output["messages"]
  → 校验最后消息为无 tool_calls 的 AIMessage
  → 替换 self.messages，返回最终 AIMessage.text
```

run()/arun() 只返回最终文本，不把 token、日志或工具进度拼入答案。完整原始消息保留系统规则、工具请求 ID、ToolMessage artifact 和模型元数据；下一轮提交完整历史，不能再次追加同一终态列表。终态缺失、消息为空、最终仍是工具结果/工具请求时抛错。

使用 Checkpointer 时，执行前先保存带稳定消息 ID 的用户输入；异常或取消后合并最新检查点、已完成工具结果与已收到的助手正文/reasoning 片段并保存，不将部分输出伪装为成功回答。取消继续向上传播。下一轮只为缺失结果的旧工具请求补充说明中断、结果未知的 error ToolMessage，保留已有结果，再附加新用户输入启动模型；不以 None 恢复旧工具节点，因此不会由恢复逻辑重复执行旧调用。模型仍可按新指令主动选择工具。底层无 Checkpointer 的 Conversation 只保证已完成的内存历史；应用 CLI/API 始终配置 SQLite。存储本身不可用、强制杀进程或未收到的输出不保证保存；文件与外部副作用不会回滚。

### 低层历史加载

await conversation.load_history(thread_id) 只从当前 Agent 的 Checkpointer 加载根图最新状态，不运行模型/工具、不重新扫描 Skills、不读写索引，也不打印。它复制当前配置、替换 thread_id，并清除 checkpoint_id、checkpoint_ns、checkpoint_map，避免之后从旧具体快照分支。成功才同时替换 messages/config，保留原始消息对象；空白 ID、目标无检查点或查询失败不改变当前状态。待执行节点或缺少最终 AIMessage 不阻止加载；缺失工具结果只在用户发出下一轮输入时补齐。取消也传播。调用方须与 run/arun 顺序使用；需要互斥应经 Manager。

逐行 CLI 的 terminal.display_history(messages) 与 TUI 的历史控件独立按历史顺序显示用户、助手、工具请求和结果；过滤系统提示词、artifact 和模型元数据，不重放工具开始/完成通知。工具名缺失用调用 ID，空历史提示暂无内容。字段过滤不等于正文或参数脱敏。

### 索引与检查点

SessionStore 四个异步方法分别连接并关闭预建 sessions 表：insert_session、get_session、list_sessions、update_session_updated_at。路径 expanduser/resolve，数据库使用 mode=rw 防止误建空库；错误向上传播。列表精确匹配目录，按 updated_at 降序、created_at 降序、thread_id 升序排序，不归并 Git 根目录。

SessionRecord 包含 thread_id、workspace_path、title、created_at、updated_at；更新时间仅改目标 UTC 秒时间，不修改创建时间。Manager 在显式激活及成功轮次后刷新；只列出或读取历史不刷新。HTTP 显式创建和 CLI 延迟创建不同，但均经 Manager 登记。没有索引/检查点跨表事务，索引存在不证明运行成功；仅有索引、无检查点是合法空会话。表结构与边界见[索引测试](tests/store.md)。

## 5. Agent、流和输出

`Agent.invoke()` / `await Agent.ainvoke()` 分别透传底层同步/异步调用；异步执行路径支持同步工具及只有异步实现的工具，同步路径不会自动执行异步工具。包装层不使用 `asyncio.run()` 或自行调度工具。

`Agent.stream_event()` 返回原始 `GraphRunStream`；`await Agent.astream_event()` 返回原始 `AsyncGraphRunStream`。两者均只接受 `version="v3"`，获取流本身不会运行模型，消费事件或获取 output 才推进执行。

同步使用 `with agent.stream_event(...) as stream`；异步使用 `async with await agent.astream_event(...) as stream`、`async for` 消费投影、`await stream.output()` 读取终态。提前退出、异常或任务取消均经过上下文清理。v3 自己管理通道，不能沿用旧接口的 `stream_mode`、`subgraphs` 或 include/exclude 过滤参数。

| 读取入口 | 语义 |
| --- | --- |
| 原始事件 `event["method"] / event["params"]` | v3 协议通知，不是 v2 的 event/data |
| `stream.messages` | 每次模型调用的输出流，并非只有最后一次调用 |
| `message.text` | 当前模型调用的文本片段；模型只生成工具请求时可能为空 |
| `message.tool_calls` / `message.output.tool_calls` | 模型提出的工具调用请求 |
| `stream.tool_calls` | 工具实际执行的输入、增量、完成结果或错误 |
| `stream.values` | Agent 状态快照，通常不是消息增量 |
| `stream.output` / `await stream.output()` | 同步属性 / 异步方法；最终状态字典，`["messages"]` 含此次输入历史与执行产生的完整消息 |
| `context=` | 运行上下文；不是自动发送给模型的对话历史 |

Conversation 通过可选 event_handler 发送 RunEvent（助手开始/正文增量/reasoning 增量/结束、工具开始/增量/完成/失败、运行失败及 Skills 诊断；附带消息 ID 和工具调用 ID），默认 None 完全静默。events.py 只定义数据与回调类型；逐行 CLI 的 terminal.print_event 渲染终端，历史由 terminal.display_history 单独展示；TUI 的同步回调只投递 StreamEvent，再由 UI 消息处理器渲染。回调仅限快速同步操作，不支持网络等待或异步背压；事件不是持久化消息，也不是 SSE。Manager 每轮单独绑定回调，不会把 CLI 渲染泄漏到同实例后续 HTTP 操作。

Conversation 同步/异步都只订阅一次根图原始事件，由同一 _RunEvents 投影处理 messages/tools，不另建并行消费任务。原因是每工具 output_deltas 为惰性订阅：顺序消费第一个工具时，另一个并行工具可能已输出并结束，之后再订阅会永久丢掉增量。直接消费原始 tools 事件避免该竞态，并按调用 ID 关联开始/进度/终态；退出上下文负责取消和等待底层图执行。根图 messages 的 data 是 (协议片段或完整消息, metadata)，按模型 run_id 维护消息投影，完整 AIMessage 作为兼容回退；不把用户消息、ToolMessage 或旧 token chunk 当成助手完整回答。

每条模型消息按内容块片段顺序分离正文和 reasoning，finish 只补未发尾部，避免重发完整块；同步/异步共用此投影。当前按根图事件投递顺序处理，但不承诺所有并行任务的真实发生时间全序，也不输出所有状态快照或子图事件。网络 seq 仅描述 Adapter 的发送顺序。

HTTP 的 RunStream 只把快速同步回调投影到有限队列，不在 core 回调里等待网络。响应发送限制事件数、编码后字节和单次发送等待时间，超限取消运行，不静默丢弃正文；单独终态和正在发送的帧也有有限额外占用。SSE 序号只表示 Adapter 发送顺序；run.completed 附带权威最终 answer/warnings，run.failed 使用稳定安全错误；内部异常原文、artifact 不直接串行化。无事件时发送注释心跳。响应整体 finally 取消并等待关联运行，覆盖首个 send 失败、发送超时、断线和取消域；JSON 断线仍不保证取消。没有后台继续执行、查询或重连补发。详见 [HTTP 协议](frontend-api.md)与[流式测试](tests/api-runtime-streaming.md)。

过程通知不等于消息：每段 token、工具开始提示、进度片段不一定独立保存在历史中；最终工具返回值才由底层形成工具消息。工具执行由 LangGraph 完成，Conversation 不根据调用请求再次手动执行。

v3 仍是实验性协议。cli.app.main() 在交互启动前过滤对应的实验性提示；过滤 LangChainBetaWarning 只影响显示，不保证升级兼容。

## 6. 工具与文件范围

当前静态注册顺序为 `[edit, read, write, bash]`。新增工具在 `tools/` 定义 `@tool` 函数，并显式注册；同步更新注册集合测试、Agent 组装测试与 [工具测试说明](tests/tools.md)。

| 工具 | 当前约定 |
| --- | --- |
| read | UTF-8 读取；offset 从 1 开始；limit 是布尔开关，True 最多读取 50 行，并非整数行数 |
| write | 创建或覆盖文件；父目录必须存在，空字符串可清空文件，不自动创建父目录 |
| edit | 精确文本替换；old_string 非空；replace_all 必须显式提供，多处匹配未授权时拒绝修改 |
| bash | POSIX/Bash，同步执行；stdin 关闭；超时 1～120 秒、默认 30 秒；超时/调用内异常时终止其进程组 |

文件工具相对路径和 Bash 默认工作目录均基于进程当前工作目录，不是配置目录 `~/.omt`。当前没有独立的 workspace 沙箱。

Bash 返回 exit_code、stdout、stderr、timed_out、truncated。非零退出码作为结果交给模型分析，不自动抛 Python 异常；`[工具完成]` 表示调用已返回，不代表命令退出码是 0。输出在完整捕获后分别截断至 20000 字符，不是内存限额，也不是实时日志流。

`bootstrap.build_agent()` 为内置、额外和 MCP 工具统一安装 `core.middlewares_manager.load_middlewares()` 返回的保护策略，运行中切换模型后重建 Agent 也沿用此入口；底层 `Agent` 封装不隐式安装 middleware，仍允许独立调用方自定义列表。每个策略独立放在 `src/omt/core/middlewares/` 文件中，当前 `tool_error.py` 继承预置 `ToolRetryMiddleware`：

- 首次失败后最多重试 3 次（最多执行 4 次），等待基准为 1、2、4 秒，倍数为 2，配置上限 8 秒并启用 ±25% jitter。当前实际等待最高为 5 秒；预置实现先限幅后抖动，若未来调整次数需重新核对上限。
- 执行前按模型可见的工具字段拒绝顶层未知参数，避免默认 Pydantic schema 静默丢弃额外字段；不修改原 schema。明确开放额外字段或使用组合/动态字段的 JSON schema 保留原有契约，不按简单白名单推断。未知参数及其余 BaseTool 参数 schema 校验失败均不重试，返回包含校验原因及“请重新调用 tool”的参数修正模板；内部 TypeError 等执行异常不因异常类型而被误判为模型参数错误。
- 其他执行异常重试耗尽后返回“工具错误：异常类型: 原因”的 error 工具消息，让模型继续处理，不直接中断会话；取消和图暂停信号继续传播。
- 仅复制本次调用的工具错误配置，不修改注册实例；关闭工具自身的 ToolException 消息转换，避免适配器先吞掉异常。工具主动返回的结果（包括错误状态消息或 Bash 非零退出码）不自动按异常重试。测试与限制见 [Middleware 测试](tests/middleware.md)。

工具有当前用户的文件和进程权限，可产生不可逆副作用。重试不能保证幂等或撤销已发生的部分执行，可能重复副作用。目录解析、输入校验和超时都不等于沙箱；不向不可信调用方承诺隔离、审批或全面的后台进程管理。

### Skills 发现能力与 Conversation 接入

`skills.py` 提供独立能力，由 Conversation 在空会话初始化时调用。bootstrap 加载基础提示词，Manager 将其与 Skills 搜索目录传入 Conversation，合并为初始 SystemMessage；恢复已有历史不重新发现 Skills：

- `discover_skills(roots: Sequence[Path]) -> SkillDiscoveryResult` 只扫描调用方传入的目录，递归寻找 `SKILL.md`，不默认搜索 HOME/cwd。返回 `skills` 和字符串 `diagnostics`。
- `SkillDefinition` 保存名称、描述和文件绝对路径，不保存正文。使用安全 YAML 加载，校验非空字符串、名称格式及名称/描述长度，忽略额外字段的运行时语义；接受 UTF-8 BOM 和多行描述。
- 按根目录传入顺序、目录内路径排序处理，同名后发现者覆盖前者并诊断；同一真实文件路径只处理一次，重复根目录不会重新恢复旧版本。结果按名称排序。
- 缺失目录正常跳过；无效根目录、非普通文件、读取失败或头部无效均诊断并继续。诊断不包含 YAML 原文；每次发现重新读取，不缓存。
- `render_skills_prompt(skills) -> str` 只渲染 Markdown 元数据目录与加载规则，无 Skills 时返回空串。说明要求模型调用现有 `read(file=绝对路径, offset=1, limit=False)` 读取完整正文，并按 Skill 所在目录解析相对资源路径；模块不保证模型一定遵循说明。

目录发现不是信任或沙箱机制。普通文件符号链接可以指向目录外；没有文件大小或提示词预算限制，只应扫描可信根目录。当前不提供 Skill 脚本自动执行、权限审批、显式命令或独立的 Skill 加载状态机。验证范围见 [Skills 测试说明](tests/skills.md)。

## 7. 修改定位与当前限制

| 变更目标 | 优先修改 | 回归依据 |
| --- | --- | --- |
| 输入、退出、命令和终端展示 | cli/app.py、commands.py、terminal/ | [TUI 测试](tests/tui.md)、[逐行 CLI 测试](tests/cli.md)、[/resume 测试](tests/resume.md) |
| 共用资源组装和配置 | bootstrap.py、configuration.py；入口各自 settings.py | [配置与组装测试](tests/session-and-config.md)、CLI/HTTP 测试 |
| 会话加载、互斥、失败与关闭 | session_manager.py | [HTTP/Manager 测试](tests/api.md)、CLI 测试 |
| 历史、返回文本和过程事件 | conversation.py、events.py | [Conversation 测试](tests/conversation.md) |
| SQLite 会话元数据 | store.py | [会话索引测试](tests/store.md) |
| 增减开放厂商、统一 SDK 参数 | ai/models_manager.py、ai/litellm_backend.py；不新增厂商 HTTP 模块 | [模型测试](tests/ai-models.md) |
| 底层调用参数、协议、中断/恢复 | agent/agent.py | [Agent 测试](tests/agent.md) |
| 工具或 Skill | tools/、tools_manager.py、skills.py | [工具测试](tests/tools.md)、[Skills 测试](tests/skills.md) |
| 基础系统提示词 | prompts/system.md、prompts/__init__.py、bootstrap.py | [提示词测试](tests/prompts.md)、CLI 集成测试 |

当前不提供 OAuth 登录/刷新、自动选择上次会话、/sessions 别名、按旧图节点自动续跑、工具沙箱/审批、Bash 实时增量输出或自动 AST 工具发现。HTTP 已支持 SSE 和断线尝试取消，但没有后台任务、独立取消接口、事件补发、按 Session 模型持久化或多用户。应用支持失败/取消后带上下文的新一轮对话，不等于 LangGraph Command 暂停点恢复。

源码跟踪注意：交付前使用 git check-ignore -v <path> 检查新增文件，保持源码可跟踪并保留敏感配置的忽略保护。

测试执行方式和配置隔离要求见[测试规范与索引](tests/README.md)。
