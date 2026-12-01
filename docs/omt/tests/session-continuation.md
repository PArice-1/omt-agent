# 中断会话的上下文保留与继续测试

## 对象与目的

- 源码：`backend/src/omt/core/conversation.py`、`session_manager.py`、CLI 入口及前端工作台控制器。
- 核心测试：[test_interrupted_conversation.py](../../../backend/tests/core/test_interrupted_conversation.py)、[test_conversation_history.py](../../../backend/tests/core/test_conversation_history.py)。
- 入口测试：[test_api.py](../../../backend/tests/api/test_api.py)、[test_runtime_streaming.py](../../../backend/tests/api/test_runtime_streaming.py)、[CLI 测试](cli.md)、[TUI 测试](tui.md)。
- Web 测试：[控制器](../../../frontend/src/features/workspace/model/controller.test.ts)、[用户流程](../../../frontend/src/features/workspace/workspace.test.tsx)、[浏览器流程](../../../frontend/tests/e2e/workspace.spec.ts)。

应用不再维护失败会话黑名单，也不因检查点存在待执行节点或缺少最终 AIMessage 而拒绝读取/继续。失败仍报告为失败，取消仍传播取消；用户在原会话输入“继续”等新指令才会发起下一轮，不自动重试旧输入。

应用使用 SQLite Checkpointer：执行前先保存带消息 ID 的用户输入，失败/取消后保留最新检查点、已经完成的工具结果及已收到的部分正文/reasoning。下一轮保留已有工具结果，只为缺失结果的调用补充中断/结果未知的 error ToolMessage，以满足模型消息协议；不以 `None` 恢复旧工具节点。原系统提示词、Skills 目录和已读入历史的技能正文继续使用，不重新扫描或清空。

## 场景与验收

| 场景 | 输入 / 前置条件 | 可观察结果 | 对应测试 |
| --- | --- | --- | --- |
| 模型请求失败 | 首次请求抛本地异常；参数化 JSON/SSE 与是否关闭并重建应用 | 响应不暴露异常原文，历史包含原指令；读取不调用模型；同 ID 输入“继续”成功，新模型请求包含原指令与新输入各一次 | test_failed_model_context_survives_and_continues |
| 工具执行失败 | 假工具抛带私有标记的异常，下一轮模型正常回答 | 失败响应脱敏；原会话仍可读；继续时缺失调用得到明确中断结果，旧工具不由恢复逻辑重放 | test_http_failed_run_keeps_context_and_accepts_explicit_continuation |
| 已完成技能读取后失败 | 工具返回模拟技能正文，随后模型请求失败 | 历史保留原工具结果，继续时模型收到技能正文，工具只执行一次，系统消息不重复 | test_completed_skill_tool_context_is_not_replayed_after_failure |
| 部分文本后失败 | 本地流输出 reasoning 与正文后抛错，关闭并重新打开 SQLite | 部分正文、独立 reasoning 和原指令可恢复，下一轮保留这些上下文并生成剩余回答；磁盘与会话历史一致 | test_async_partial_output_survives_sqlite_reopen_and_continues |
| 同步入口中断 | 本地同步流产生部分正文后抛错 | 原错误传播，部分正文保留；显式继续后历史不重复，不把部分正文当作成功回答 | test_sync_partial_output_is_retained_and_can_continue |
| 创建流失败 | 流创建方法在图执行前抛错 | 已接纳的原指令仍能从检查点恢复；恢复后“继续”包含原始任务 | test_stream_creation_failure_keeps_original_input |
| 旧检查点含待执行工具 | 一次请求包含两个工具调用，其中一个已有真实结果和 artifact | 加载不执行任何工具；继续时仅补缺失调用的 error 结果，保留已有 artifact，不重放旧节点 | test_pending_tool_calls_are_closed_without_replaying_completed_tools |
| 待执行模型与中间消息 | 真实检查点停在模型前，或最后是用户、工具消息、工具请求 | 原始上下文可读，不执行模型、不改写历史；不再要求已完成终态才能加载 | test_load_history_accepts_pending_execution_without_running_it、test_load_history_accepts_incomplete_history |
| SSE 失败后继续 | 工具抛错后收到 run.failed，再显式提交“继续” | 第一轮仍为失败，第二轮接纳并成功，不返回 session_incomplete | test_stream_rejections_and_sanitized_execution_failure |
| 断线/发送超时/取消 | 测试工具在 Event 等待时中止 ASGI 连接 | 工具 finally 执行、busy 释放、上下文可读，原 ID 的下一轮可成功；活动运行期间仍保留互斥和容量拒绝 | test_live_stream_is_incremental_and_disconnect_cleans_up |
| TUI Esc 后继续 | 真实 Textual Pilot 取消等待工具，再输入“继续” | 同一会话继续完成，旧工具只运行一次；退出时正常关闭资源 | test_cancel_or_quit_running_tool_cleans_up_and_allows_continuation |
| 切换模型/推理等级 | 已发生失败后重建 Manager | 原 ID 的历史可读、可继续；旧 Manager 仍关闭，不因删除失败标记而破坏生命周期 | test_runtime_rebuild_allows_failed_session_continuation_and_closes_managers、test_model_switch_uses_sdk_capabilities_and_allows_failed_session_continuation |
| Web 失败/取消/结果未知 | SSE 失败终态、取消终态或网络断开 | 不自动重发；请求结束后同步已保存上下文并原子替换临时视图，读取成功即可发送新消息，无人工确认门槛；历史读取失败仍可手动重读 | controller.test.ts、workspace.test.tsx、workspace.spec.ts |

## 隔离方式

所有模型均为本地假模型，工具只操作内存或等待测试 Event；SQLite、Skills 与配置仅使用临时目录，不读取真实凭据或用户数据库。API 用 TestClient/ASGI 替身，不启动真实后端。断线与取消使用可协作异步工具，测试完成后等待清理。Web 使用模拟客户端、MSW 和 Playwright 路由替身，不调用真实模型。

## 执行

从仓库根目录：

```bash
uv run --frozen --no-sync --project backend pytest -q backend/tests/core/test_interrupted_conversation.py backend/tests/core/test_conversation_history.py backend/tests/api backend/tests/cli --tb=no
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run test:e2e -- tests/e2e/workspace.spec.ts
```

## 覆盖限制

- 保存上下文依赖存储可用且应用完成清理；不承诺断电、磁盘故障、强制杀进程或从未收到的输出也能保存。未生成完的工具参数不补造为可执行调用。
- 底层不带 Checkpointer 的 Conversation 不提供磁盘持久化；应用 CLI/API 均使用 SQLite，本能力不要求改动数据库结构。
- “继续”是带已有上下文的新一轮模型请求，不是原模型请求的 token 级续传、自动重发或 LangGraph Command 暂停点恢复。
- 中断工具结果只能说明没有完成记录，不能证明没有执行或没有副作用。恢复逻辑不重放工具，但模型可能依据新指令再次调用工具，不提供恰好一次执行或回滚。
- 网络断开仍可能暂时有后台清理；用户的新输入若与活动请求冲突，仍会被 session_busy / capacity_exceeded 拒绝，而不是绕过互斥。
- 模拟技能正文验证上下文保留，不证明真实模型必定遵守技能或自动完成任务。
