"""串联固定题目、fixture、实际候选文件和原始 grader；模型/云端仅使用替身。"""

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from typing import cast
from uuid import uuid4

import pytest
from langsmith import Client
from langsmith.schemas import Dataset, Example, ExampleCreate

import benchmarks
from benchmarks import check_case, fixture_hashes, install_reference, prepare_case
from benchmarks import catalog
from benchmarks.catalog import BenchmarkError, Case, all_cases, get_case
from benchmarks.readiness import wait_for_started
from harness import run_suites
from harness.local import run_local_suites
from omt_adapter import OmtAdapterError
import main as cli
from tasks import SuiteConfig, Task, load_tasks, register_dataset
from trial import run_trial, trial_root

SUITES = ("regress",)
TASKS = [task for suite in SUITES for task in load_tasks(suite=suite)[suite]]


def workspace_from_instruction(instruction: str) -> Path:
    """通过传给真实 Agent 的公开目录约定定位，不读取隐藏状态或直接访问 trial 内部变量。"""
    return Path(cast(str, json.loads(instruction.split("\n", 1)[0].split("：", 1)[1])))


@pytest.mark.parametrize("task", TASKS, ids=[task.id for task in TASKS])
def test_each_task_accepts_reference_and_rejects_missing_or_wrong_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task: Task,
) -> None:
    """真实本地 runner 和全部上游测试：每题空目录/错误解不通过，参考解通过，原产物不变。"""
    monkeypatch.chdir(tmp_path)
    assert task.benchmark is not None
    seen: list[Path] = []

    async def agent(instruction: str) -> str:
        """替身仅在指定目录安装官方解；grader 独立运行，回答声称什么均不影响分数。"""
        workspace = workspace_from_instruction(instruction)
        assert not seen
        seen.append(workspace)
        assert workspace.parent == trial_root()
        assert task.expected_output not in instruction
        hashes = fixture_hashes(workspace)
        assert check_case(task.benchmark or "", workspace, inputs=hashes).passed is False
        install_reference(task.benchmark or "", workspace)
        return "这是做题回答，不用于客观文件评分"

    result = asyncio.run(run_local_suites({"selected": [task]}, agent))["selected"]
    assert result.failed_trials == result.unscored_trials == 0
    assert list(result.mean_scores.values()) == [1.0]
    [workspace] = seen
    case = get_case(task.benchmark)
    baseline = {name: (workspace / name).read_bytes() for name in case.artifacts}
    assert not (workspace / "test_outputs.py").exists()
    assert all((workspace / name).read_bytes() == data for name, data in baseline.items())
    evidence = workspace.parent / (workspace.name + ".evidence")
    report = cast(dict[str, object], json.loads((evidence / "verification.json").read_text()))
    if case.family != "terminal_bench":
        assert report["base_inputs"] == report["base_checked"]
        assert report["plus_inputs"] == report["plus_checked"]
    else:
        assert cast(int, report["tests"]) > 0
    for name in case.artifacts:
        _ = (workspace / name).write_text("This is not a solution\n")
    grade = check_case(task.benchmark, workspace, inputs=fixture_hashes(workspace))
    assert not grade.passed


def test_repetitions_prepare_distinct_directories_and_do_not_reuse_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """第二次 Agent 只声称完成，不能复用第一次成功的 regex.txt。"""
    monkeypatch.chdir(tmp_path)
    [task] = [task for task in TASKS if task.benchmark == "tb2-regex-log"]
    workspaces: list[Path] = []

    async def agent(instruction: str) -> str:
        """仅第一次写文件，第二次不写任何产物。"""
        workspace = workspace_from_instruction(instruction)
        assert list(workspace.iterdir()) == []
        workspaces.append(workspace)
        if len(workspaces) == 1:
            install_reference(task.benchmark or "", workspace)
        return "已完成"

    result = asyncio.run(run_local_suites({"test": [task]}, agent, trials=2))["test"]
    assert len(set(workspaces)) == 2
    assert result.mean_scores == {"terminal_bench_tests": 0.5}
    assert result.unscored_trials == 0


def test_modifying_readonly_inputs_is_a_candidate_failure(tmp_path: Path) -> None:
    """即使产物原本可通过，改动输入也必须独立失败；不把它记为基础设施缺分。"""
    key = "tb2-multi-source-data-merger"
    inputs = prepare_case(key, tmp_path)
    install_reference(key, tmp_path)
    _ = (tmp_path / "data/source_a/users.json").write_text("[]")
    result = check_case(key, tmp_path, inputs=inputs)
    assert result.passed is False
    assert "只读输入" in result.reason


@pytest.mark.parametrize("failure", [OmtAdapterError("提交指令失败：请求超时", session_id="original-session"),
                                     RuntimeError("private-secret-must-not-leak")])
def test_local_failure_preserves_trial_and_stops_unaccepted_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception,
) -> None:
    """请求超时仍保留原目录/会话；没有完成回答就不评分，不继续 POST 导致级联容量错误。"""
    monkeypatch.chdir(tmp_path)
    tasks = [Task(id=f"error_{i}", instruction="测试传输故障", expected_output="42",
                  evaluators=["exact_match"], fresh_workspace=True) for i in range(3)]
    calls = 0

    async def agent(_: str) -> str:
        """模拟已接纳但传输失败的一次执行；不返回部分回答。"""
        nonlocal calls
        calls += 1
        raise failure

    results = asyncio.run(run_local_suites({"first": tasks[:2], "second": tasks[2:]}, agent))
    assert calls == 1
    assert results["first"].failed_trials == 1
    assert results["first"].skipped_trials == results["second"].skipped_trials == 1
    assert not results["first"].mean_scores
    [workspace] = list(trial_root().iterdir())
    record = results["first"].trials[0]
    assert record["outputs"] == {"workspace": str(workspace)}
    assert record["session_id"] == ("original-session" if isinstance(failure, OmtAdapterError) else None)
    assert "private-secret" not in json.dumps(record)
    assert record["feedback"] == []


def test_non_utf8_candidate_is_wrong_answer_not_infrastructure_failure(tmp_path: Path) -> None:
    """文件已生成但不是 Python 文本，必须为 0 分，不误报缺少依赖或测试框架故障。"""
    _ = prepare_case("mbpp-plus-8", tmp_path)
    _ = (tmp_path / "solution.py").write_bytes(b"\xff\xfe\x00")
    result = check_case("mbpp-plus-8", tmp_path)
    assert result.passed is False
    assert result.details["candidate_error"] == "solution.py 不是 UTF-8 Python 源码"


def test_corrupt_resources_fail_before_any_agent_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """把资源复制到测试目录后破坏校验，不修改仓库中的上游数据。"""
    task = TASKS[0]
    root = tmp_path / "resources"
    _ = shutil.copytree(catalog.ROOT, root, ignore=shutil.ignore_patterns("__pycache__"))
    _ = (root / "licenses/evalplus.txt").write_text("broken")
    monkeypatch.setattr(catalog, "ROOT", root)

    async def forbidden_agent(_instruction: str) -> str:
        """任何调用都代表预检失效。"""
        raise AssertionError("不应调用 Agent")

    with pytest.raises(BenchmarkError, match="校验失败"):
        _ = asyncio.run(run_trial(task.instruction, forbidden_agent, fresh_workspace=True, benchmark=task.benchmark))


def test_process_timeout_does_not_reuse_previous_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """先得到成功报告，再用极短的测试专用上限杀掉 worker；不能沿用旧的成功分。"""
    key = "mbpp-plus-8"
    _ = prepare_case(key, tmp_path)
    install_reference(key, tmp_path)
    assert check_case(key, tmp_path).passed
    case = get_case(key).model_copy(update={"timeout": 0.001})
    def short_case(_key: str) -> Case:
        """仅测试本次 worker 的进程超时，不修改源清单。"""
        return case

    monkeypatch.setattr(benchmarks, "get_case", short_case)
    result = check_case(key, tmp_path)
    assert not result.passed
    assert "超过" in result.reason
    assert (tmp_path / "solution.py").is_file()


def test_local_cli_never_loads_credentials_or_creates_cloud_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公开 CLI 执行完整回归集并保存逐题反馈；不创建云端客户端或读取凭据。"""
    monkeypatch.chdir(tmp_path)

    def forbidden(**_kwargs: object) -> Client:
        """本地模式不应调用此云端入口。"""
        raise AssertionError("不能创建云端客户端或加载凭据")

    async def agent(instruction: str, *, base_url: str, timeout: float) -> str:
        """替身通过实际指令选择参考解，不替换任何 grader。"""
        assert base_url == "http://127.0.0.1:8000" and timeout == 60
        [task] = [task for task in TASKS if task.instruction in instruction]
        install_reference(task.benchmark or "", workspace_from_instruction(instruction))
        return "completed"

    monkeypatch.setattr(cli, "Client", forbidden)
    monkeypatch.setattr(cli, "load_eval_env", forbidden)
    monkeypatch.setattr(cli, "run_omt", agent)
    report = tmp_path / "result.json"
    assert cli.main(["--live", "--local", "--suite", "regress", "--report", str(report)]) == 0
    content = cast(dict[str, dict[str, object]], json.loads(report.read_text()))["regress"]
    assert content["mean_scores"] == {"evalplus_tests": 1.0, "terminal_bench_tests": 1.0}
    assert content["experiment_url"] is None
    rows = cast(list[dict[str, object]], content["trials"])
    assert len(rows) == 14
    assert all(row["outputs"] and row["feedback"] for row in rows)


def test_cloud_registration_and_sdk_runner_keep_benchmark_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实注册模块和 SDK runner 读回 benchmark 键；只替换存储与做题 Agent。"""
    monkeypatch.chdir(tmp_path)
    [task] = [task for task in TASKS if task.benchmark == "mbpp-plus-7"]
    dataset = Dataset(id=uuid4(), name="omt-mbpp_plus", created_at="2025-01-01T00:00:00Z")
    client = Client(api_url="http://127.0.0.1:1", api_key="test", auto_batch_tracing=False)
    stored: list[Example] = []

    def create_examples(_client: Client, *, examples: list[ExampleCreate], **_kwargs: object) -> None:
        """保留实际注册输入，不手工补 benchmark 字段。"""
        stored.extend(Example(id=uuid4(), dataset_id=dataset.id, inputs=item.inputs,
                              outputs=item.reference_outputs, metadata=item.metadata) for item in examples)

    def list_examples(_client: Client, **_kwargs: object) -> Iterator[Example]:
        """读回上一步注册的样例。"""
        return iter(stored)

    async def agent(instruction: str) -> str:
        """只执行一次；文件评分实际运行官方测试。"""
        install_reference(task.benchmark or "", workspace_from_instruction(instruction))
        return "done"

    def read_dataset(_client: Client, **_kwargs: object) -> Dataset:
        """只读本测试的内存 Dataset。"""
        return dataset

    monkeypatch.setattr(Client, "read_dataset", read_dataset)
    monkeypatch.setattr(Client, "list_examples", list_examples)
    monkeypatch.setattr(Client, "create_examples", create_examples)
    _ = register_dataset(client, "mbpp_plus", [task])
    assert (stored[0].inputs or {})["benchmark"] == "mbpp-plus-7"
    result = asyncio.run(run_suites({"mbpp_plus": SuiteConfig()}, client, agent, upload_runs=False))["mbpp_plus"]
    assert result.mean_scores == {"evalplus_tests": 1.0}
    assert result.unscored_trials == result.failed_trials == 0


@pytest.mark.parametrize("startup_delay", [0.0, 0.8])
def test_cancel_waits_for_started_tasks_even_when_interpreter_startup_is_slow(startup_delay: float) -> None:
    """真实测试进程在导入前延迟超过原 500ms；开始后才取消，且原 cleanup 断言仍成立。"""
    code = (f"import time; time.sleep({startup_delay})\n"
            + "import asyncio\n"
            + "async def job():\n"
            + "    try:\n"
            + "        print('Task started.', flush=True)\n"
            + "        await asyncio.sleep(10)\n"
            + "    finally:\n"
            + "        print('Cleaned up.', flush=True)\n"
            + "async def main():\n"
            + "    async with asyncio.TaskGroup() as group:\n"
            + "        group.create_task(job()); group.create_task(job())\n"
            + "asyncio.run(main())\n")
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        prefix = wait_for_started(process)
        process.send_signal(signal.SIGINT)
        out, _err = process.communicate(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
        _ = process.communicate(timeout=1)
    output = prefix + out
    assert output.count(b"Task started.") == output.count(b"Cleaned up.") == 2


def test_selection_is_exactly_four_plus_five_plus_five() -> None:
    """固定选题清单，不随执行结果、上游 main 或目录扫描动态增减。"""
    assert len(TASKS) == len(all_cases()) == 14
    assert [len(load_tasks(suite=name)[name]) for name in SUITES] == [14]
    assert sorted(get_case(task.benchmark or "").family for task in TASKS) == (["humaneval"] * 5
                                                                                      + ["mbpp"] * 5
                                                                                      + ["terminal_bench"] * 4)
    assert all(task.fresh_workspace and "llm_correctness" not in task.evaluators for task in TASKS)
