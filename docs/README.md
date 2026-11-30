# 文档导航

| 内容 | 入口 |
| --- | --- |
| 安装、CLI、API、Web 启动 | [快速开始](quickstart.md) |
| 模块依赖、运行方式与插件职责 | [整体架构](architecture.md) |
| 环境、配置与验证命令 | [开发说明](development.md) |
| Git 历史、分支归档与源目录 | [迁移记录](migration.md) |
| 本次检查结果与环境限制 | [迁移验证](verification.md) |
| OMT 模块导航 | [后端文档](omt/README.md) |
| 前后端唯一接口契约 | [HTTP / SSE 契约](omt/frontend-api.md) |
| 前端模块、状态和代理 | [前端架构](frontend/architecture.md) |
| 知识库可选安装与 MCP 接入 | [插件接入](knowledge_base/plugin.md) |
| 知识库构建与检索 | [知识库架构](knowledge_base/architecture.md) |
| 后端测试及隔离要求 | [后端测试索引](omt/tests/README.md) |
| 启动与安装脚本测试 | [脚本测试](tests/scripts.md) |
| 用 LangSmith 评测 OMT、注册 suite 与查看报告 | [OMT 评测](evals.md) |
| 14 题公开 benchmark、输入准备、执行评分与复现 | [Benchmark 接入](evals-benchmark-integration.md) |
| 基础回归集 14 道题的自然语言说明、实际验收与能力边界 | [评测题目清单](evals-test-inventory.md) |
| 三道 Agent 进阶题、客观验收和回归集迁移 | [Agent 进阶题集](evals-agent-boundary.md) |

各模块 README 保留使用说明；架构、接口与专题文档统一在本目录维护。已有专题中的 uv/npm 命令按对应模块目录执行，根目录命令见开发说明。
