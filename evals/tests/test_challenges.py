"""通过任务加载、本地/云端 runner 和真实候选验收验证进阶题；模型与云端只用替身。"""

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path
import shutil
from typing import cast
from uuid import uuid4

from langsmith import Client
from langsmith.schemas import Dataset, Example, ExampleCreate
import pytest

import challenges
from challenges import ChallengeError, check_challenge, get_challenge, input_hashes, install_reference, prepare_challenge
from harness import run_suites
from harness.local import run_local_suites
import main as cli
from tasks import SuiteConfig, Task, load_tasks, register_dataset
from trial import run_trial, trial_root

SUITES = ("repo_repair", "resumable_import", "async_lifecycle")


def workspace_from_instruction(instruction: str) -> Path:
    """从公开目录提示读取本次目录，不访问 runner 私有状态。"""
    line = next(line for line in instruction.splitlines() if line.startswith("本次任务目录（JSON 字符串）："))
    return Path(cast(str, json.loads(line.split("：", 1)[1])))


def test_task_inventory_keeps_regress_and_three_independent_challenges() -> None:
    """基础题完整保留且不重复发现；三道新题具有客观评分器与版本绑定。"""
    groups = load_tasks()
    regress = groups["regress"]
    assert len(regress) == 14
    assert len({task.id for task in regress}) == 14
    assert len({task.benchmark for task in regress}) == 14
    assert not {"humaneval_plus", "mbpp_plus", "terminal_bench"}.intersection(groups)
    for suite in SUITES:
        [task] = groups[suite]
        assert task.id == task.challenge == suite + "_v1"
        assert task.benchmark is None and task.fresh_workspace
        assert task.evaluators == ["agent_boundary_tests"]
        assert get_challenge(task.challenge or "").artifacts


@pytest.mark.parametrize("suite", SUITES)
def test_reference_passes_real_local_runner_and_initial_material_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suite: str,
) -> None:
    """初始工程/空答案不能通过；仅替换做题 Agent，真实准备、评分和证据链必须完整。"""
    monkeypatch.chdir(tmp_path)
    [task] = load_tasks(suite=suite)[suite]
    seen: list[Path] = []

    async def agent(instruction: str) -> str:
        """在独立目录安装正确实现，最终回答不参与客观评分。"""
        workspace = workspace_from_instruction(instruction)
        seen.append(workspace)
        key = task.challenge or ""
        case = get_challenge(key)
        baseline = input_hashes(case, workspace)
        assert not check_challenge(key, workspace, inputs=baseline).passed
        assert task.expected_output not in instruction
        install_reference(key, workspace)
        return "候选已保存"

    result = asyncio.run(run_local_suites({suite: [task]}, agent))[suite]
    assert result.mean_scores == {"agent_boundary_tests": 1.0}
    assert result.failed_trials == result.unscored_trials == 0
    assert len(seen) == 1 and seen[0].parent == trial_root()
    record = result.trials[0]
    outputs = cast(dict[str, str], record["outputs"])
    assert outputs["challenge"] == task.challenge
    evidence = seen[0].parent / (seen[0].name + ".evidence")
    checks = cast(dict[str, dict[str, bool]], json.loads((evidence / "verification.json").read_text()))["checks"]
    assert checks and all(checks.values())
    # 验证只在副本中写数据库和生成测试数据，原候选目录不被测试补答案或污染。
    assert not list(seen[0].glob("*.sqlite"))


@pytest.mark.parametrize("suite", SUITES)
def test_modifying_immutable_material_is_zero_not_missing_score(tmp_path: Path, suite: str) -> None:
    """改题面不能绕过校验；错误独立于候选本身是否正确。"""
    key = suite + "_v1"
    hashes = prepare_challenge(key, tmp_path)
    install_reference(key, tmp_path)
    _ = (tmp_path / "README.md").write_text("changed")
    result = check_challenge(key, tmp_path, inputs=hashes)
    assert result.passed is False and "不可变材料" in result.reason


@pytest.mark.parametrize(("suite", "file", "before", "after"), [
    ("repo_repair", "ledger/service.py", 'raise ValueError("event conflict")', "return False"),
    ("repo_repair", "ledger/service.py", 'raise ValueError("insufficient balance")', "pass"),
    ("resumable_import", "importer.py", "if args.fail_after == processed:", "if False:"),
    ("resumable_import", "importer.py", "if len(lines) < count or hashlib.sha256(prefix).hexdigest() != digest:", "if False:"),
    ("async_lifecycle", "scheduler.py", "results[active.pop(task)] = task.result()", "results[active.pop(task)] = None"),
    ("async_lifecycle", "scheduler.py", "await asyncio.shield(drain)", "await drain"),
])
def test_typical_incomplete_solutions_are_rejected(
    tmp_path: Path, suite: str, file: str, before: str, after: str,
) -> None:
    """构造保留大部分正确行为的缺陷版本，证明验收能区分特定边界而不只抓空答案。"""
    key = suite + "_v1"
    hashes = prepare_challenge(key, tmp_path)
    install_reference(key, tmp_path)
    path = tmp_path / file
    source = path.read_text()
    assert source.count(before) == 1
    _ = path.write_text(source.replace(before, after))
    result = check_challenge(key, tmp_path, inputs=hashes)
    assert result.passed is False
    assert any(value is False for value in cast(dict[str, bool], result.details["checks"]).values())


def test_corrupt_challenge_fails_before_agent_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """只破坏临时资源副本，固定材料不一致时不能先计费再报错。"""
    root = tmp_path / "resources"
    _ = shutil.copytree(challenges.ROOT, root, ignore=shutil.ignore_patterns("__pycache__"))
    _ = (root / "repo_repair_v1/fixture/README.md").write_text("broken")
    monkeypatch.setattr(challenges, "ROOT", root)

    async def forbidden(_instruction: str) -> str:
        """若执行到这里，代表预检没有阻止请求。"""
        raise AssertionError("不能调用 Agent")

    with pytest.raises(ChallengeError, match="校验失败"):
        _ = asyncio.run(run_trial("test", forbidden, fresh_workspace=True, challenge="repo_repair_v1"))


def test_challenge_requires_exclusive_fresh_workspace() -> None:
    """任务模型拒绝缺目录和 benchmark/challenge 双重绑定。"""
    [task] = load_tasks(suite="repo_repair")["repo_repair"]
    for changes in ({"fresh_workspace": False}, {"benchmark": "mbpp-plus-8"}):
        with pytest.raises(ValueError, match="challenge"):
            _ = Task.model_validate({**task.model_dump(), **changes})


def test_public_local_cli_emits_detailed_challenge_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公开 CLI 读取实际新题，完整执行客观验证，且不创建云端客户端或加载凭据。"""
    monkeypatch.chdir(tmp_path)

    def forbidden(**_kwargs: object) -> Client:
        """本地模式不能走云端初始化。"""
        raise AssertionError("不能创建云端客户端或读取凭据")

    async def agent(instruction: str, *, base_url: str, timeout: float) -> str:
        """只替换模型回答生成，保留目录准备与评分。"""
        assert base_url and timeout > 0
        install_reference("resumable_import_v1", workspace_from_instruction(instruction))
        return "done"

    monkeypatch.setattr(cli, "Client", forbidden)
    monkeypatch.setattr(cli, "load_eval_env", forbidden)
    monkeypatch.setattr(cli, "run_omt", agent)
    report = tmp_path / "report.json"
    assert cli.main(["--live", "--local", "--suite", "resumable_import", "--report", str(report)]) == 0
    result = cast(dict[str, dict[str, object]], json.loads(report.read_text()))["resumable_import"]
    assert result["mean_scores"] == {"agent_boundary_tests": 1.0}
    rows = cast(list[dict[str, object]], result["trials"])
    feedback = cast(list[dict[str, object]], rows[0]["feedback"])
    assert cast(dict[str, object], feedback[0]["extra"])["checks"]


def test_cloud_registration_and_real_sdk_keep_challenge_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """注册后从真实 SDK runner 读回版本键；只替换远端存储和做题 Agent。"""
    monkeypatch.chdir(tmp_path)
    tasks = [load_tasks(suite=suite)[suite][0] for suite in SUITES]
    dataset = Dataset(id=uuid4(), name="omt-advanced", created_at="2025-01-01T00:00:00Z")
    client = Client(api_url="http://127.0.0.1:1", api_key="test", auto_batch_tracing=False)
    stored: list[Example] = []

    def read_dataset(_client: Client, **_kwargs: object) -> Dataset:
        """云端存储替身不访问真实账户。"""
        return dataset

    def list_examples(_client: Client, **_kwargs: object) -> Iterator[Example]:
        """读回真实注册模块写入的样例。"""
        return iter(stored)

    def create_examples(_client: Client, *, examples: list[ExampleCreate], **_kwargs: object) -> None:
        """保留完整 inputs，不在替身中补入 challenge。"""
        stored.extend(Example(id=uuid4(), dataset_id=dataset.id, inputs=item.inputs,
                              outputs=item.reference_outputs, metadata=item.metadata) for item in examples)

    async def agent(instruction: str) -> str:
        """根据原始题意选择参考实现，仍执行真实 verifier。"""
        [task] = [task for task in tasks if task.instruction in instruction]
        install_reference(task.challenge or "", workspace_from_instruction(instruction))
        return "done"

    monkeypatch.setattr(Client, "read_dataset", read_dataset)
    monkeypatch.setattr(Client, "list_examples", list_examples)
    monkeypatch.setattr(Client, "create_examples", create_examples)
    _ = register_dataset(client, "advanced", tasks)
    assert {(example.inputs or {})["challenge"] for example in stored} == {task.challenge for task in tasks}
    result = asyncio.run(run_suites({"advanced": SuiteConfig()}, client, agent, upload_runs=False))["advanced"]
    assert result.trial_count == 3 and result.mean_scores == {"agent_boundary_tests": 1.0}
    assert result.failed_trials == result.unscored_trials == 0
