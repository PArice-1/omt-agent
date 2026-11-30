# OMT Agent 评测

本项目使用 LangSmith，按 suite 注册 Dataset、异步运行 Experiment。每条任务在 JSON 里选择评分器。完整使用说明、任务格式和离线验证命令见 [OMT 评测文档](../docs/evals.md)。

Docker 入口统一在 [`scripts/evals/`](../scripts/evals/)：`setup.sh` 构建唯一测试镜像并交互配置/注册 suite，`web.sh` 启动完整前端及 API，`run.sh` 开始真实评测。三者均支持 `--help`。backend、evals 和前端位于同一个 `omt` 容器，API 与评测共用任务工作目录，详见 [单容器流程](../docs/evals.md#docker-单容器测试工作台)。

基础 14 题统一选择 `regress`；新题分别选择 `repo_repair`、`resumable_import`、`async_lifecycle`。题意、初始材料、客观验收及旧 Dataset 的迁移注意事项见 [Agent 进阶题集](../docs/evals-agent-boundary.md)。

`python register_datasets.py --help` 和 `python main.py --help` 可查看两种入口的参数。注册命令会访问 LangSmith；实际调用 OMT 需显式传入 `--live`。
