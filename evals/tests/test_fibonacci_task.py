"""验证斐波那契任务从注册、新目录执行到文件/LLM 评分，所有模型与云端请求使用替身。"""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from langsmith import Client
from langsmith.schemas import Dataset, Example, ExampleCreate, Run

from graders.artifact_evaluators import fibonacci_function
from graders.graders import get_evaluators, grade_trial
from graders.llm_evaluators import make_omt_judge
from harness import run_suites
from tasks import TASKS_DIR, SuiteConfig, load_task_file, register_dataset
from trial import run_trial, trial_root


CORRECT = '''from pathlib import Path

def print_fibonacci(n: int = 10) -> None:
    assert Path.cwd() == Path(__file__).resolve().parent
    values = []
    a, b = 0, 1
    for _ in range(n):
        values.append(str(a))
        a, b = b, a + b
    print(" ".join(values))

if __name__ == "__main__":
    print_fibonacci()
'''


def test_registered_task_runs_each_repetition_in_a_new_shared_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 SDK runner 重复两次；grader 真正从 Agent 写入目录加载候选代码，而不是读回答。"""
    monkeypatch.chdir(tmp_path)
    [task] = load_task_file(TASKS_DIR / "coding/task_fibonacci.json")
    assert task.fresh_workspace
    dataset = Dataset(id=uuid4(), name="omt-coding", created_at="2025-01-01T00:00:00Z")
    client = Client(api_url="http://127.0.0.1:1", api_key="test", auto_batch_tracing=False)
    stored: list[Example] = []

    def create_examples(*, examples: list[ExampleCreate], **_kwargs: object) -> None:
        """模拟注册并读回，确保 fresh_workspace 不会在上传 Dataset 时丢失。"""
        for example in examples:
            stored.append(Example(id=uuid4(), dataset_id=dataset.id, inputs=example.inputs,
                                  outputs=example.reference_outputs, metadata=example.metadata))

    workspaces: list[Path] = []
    seen: list[str] = []

    async def agent(instruction: str) -> str:
        """在真正的临时任务目录写文件；每次开始时必须为空，且不接收参考答案。"""
        first, _remaining = instruction.split("\n", 1)
        workspace = Path(cast(str, json.loads(first.split("：", 1)[1])))
        assert workspace.parent == trial_root()
        assert list(workspace.iterdir()) == []
        assert task.expected_output not in instruction
        workspaces.append(workspace)
        _ = (workspace / "fibonacci.py").write_text(CORRECT)
        return CORRECT

    async def judge(prompt: str) -> str:
        """假 LLM 评委收到源代码和参考要求；文件是否真实存在由另一个 grader 独立验证。"""
        seen.append(prompt)
        assert CORRECT in json.loads(prompt.split("\n评审材料（JSON）：\n", 1)[1])["answer"]
        return '{"passed":true,"reason":"递推代码满足要求"}'

    def list_examples(**_kwargs: object) -> Iterator[Example]:
        """读回本测试注册的 Dataset 内容，不访问云端。"""
        return iter(stored)

    with (
        patch.object(Client, "read_dataset", return_value=dataset),
        patch.object(Client, "list_examples", side_effect=list_examples),
        patch.object(Client, "create_examples", side_effect=create_examples),
    ):
        _ = register_dataset(client, "coding", [task])
        assert stored[0].inputs == {"instruction": task.instruction, "fresh_workspace": True}
        result = asyncio.run(run_suites(
            {"coding": SuiteConfig()}, client, agent, trials=2,
            upload_runs=False, judge=make_omt_judge(judge),
        ))["coding"]
    assert result.mean_scores == {"fibonacci_function": 1.0, "llm_correctness": 1.0}
    assert result.failed_trials == result.unscored_trials == 0
    assert len(set(workspaces)) == 2
    assert len(seen) == 2
    assert all((workspace / "fibonacci.py").is_file() for workspace in workspaces)


@pytest.mark.parametrize("source", [
    None,
    "def print_fibonacci(n=10):\n    print('0 1 1 2 3 5 8 13 21 34')\n",
    "print('0 1 1 2 3 5 8 13 21 34')\n",
    "def print_fibonacci(:\n    pass\n",
    "import os; os._exit(0)\n",
])
def test_claiming_success_or_incorrect_files_do_not_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str | None,
) -> None:
    """没有落盘、硬编码、只有顶层打印、语法错误和提前退出均不能凭成功回答通过。"""
    monkeypatch.chdir(tmp_path)

    async def agent(instruction: str) -> str:
        """只在指定的新目录写候选文件；故意让回答与实际行为不一致。"""
        workspace = Path(cast(str, json.loads(instruction.split("\n", 1)[0].split("：", 1)[1])))
        if source is not None:
            _ = (workspace / "fibonacci.py").write_text(source)
        return "已完成，全部测试通过"

    outputs = asyncio.run(run_trial("写函数", agent, fresh_workspace=True))
    run_id = uuid4()
    run = Run(id=run_id, trace_id=run_id, name="target", run_type="chain", start_time=datetime.now(UTC), outputs=outputs)
    example = Example(id=uuid4(), metadata={"evaluators": ["fibonacci_function"]})
    [feedback] = asyncio.run(grade_trial(run, example, registry=get_evaluators())).get("results", [])
    assert feedback.score == 0.0


def test_hanging_candidate_times_out_and_leaves_files_for_diagnosis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公开 grader 的默认 5 秒上限终止测试创建的死循环，并保留产物。"""
    monkeypatch.chdir(tmp_path)
    workspace = trial_root() / "trial-hanging"
    workspace.mkdir(parents=True)
    _ = (workspace / "fibonacci.py").write_text("while True:\n    pass\n")
    run_id = uuid4()
    run = Run(id=run_id, trace_id=run_id, name="target", run_type="chain", start_time=datetime.now(UTC),
              outputs={"workspace": str(workspace)})
    grade = asyncio.run(fibonacci_function(run, Example(id=uuid4())))
    assert grade.score == 0.0
    assert "超时" in (grade.comment or "")
    assert (workspace / "fibonacci.py").exists()
