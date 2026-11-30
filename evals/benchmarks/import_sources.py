"""从固定版本的本地上游源码/压缩包导入 14 题；不联网、不执行参考解、不调用模型。"""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
from typing import cast

ROOT = Path(__file__).resolve().parent
TB_REVISION = "2fd12b88aafdd04a52c298e3940bcb189f9766d6"
EP_REVISION = "26d6d00bb1fd0fa37f39c99d5290da67891d1c5e"
TB_TASKS = ("regex-log", "log-summary-date-ranges", "cancel-async-tasks", "multi-source-data-merger")
SELECTION = {"humaneval": (0, 1, 13, 27, 31), "mbpp": (6, 7, 8, 11, 12)}
ARCHIVE_SHA256 = {"humaneval": "272720b90ac375502c8ed23cd791c2a93dfb22a911641a494da74a426c09f101",
                  "mbpp": "af43697e8791c4c149bdfd6b489d8b5412507551ac20e28a439f650b8225db63"}


def _digest(data: bytes) -> str:
    """记录 SHA-256，供运行前验证所用测试与数据没有漂移。"""
    return hashlib.sha256(data).hexdigest()


def _blob(source: Path, revision: str, name: str) -> bytes:
    """只从指定 Git commit 读取文件，忽略 checkout 中的无关修改。"""
    return subprocess.check_output(["git", "-C", str(source), "show", f"{revision}:{name}"])


def _write(path: Path, data: bytes) -> None:
    """更新本脚本负责的导入产物；不清理目录或触碰运行数据。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_bytes(data)


def _json(path: Path, value: object) -> None:
    """用固定排序写 UTF-8 JSON，保证相同输入得到相同导入文件。"""
    _write(path, (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode())


def _adapt(data: bytes) -> bytes:
    """仅重定位任务路径；删除参考解中的 apt 安装行，所需 GNU 工具由镜像提供。"""
    text = data.decode().replace("/app/", "./").replace("/data/", "./data/")
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith("apt-get ")).encode()


def build(terminal_source: Path, evalplus_source: Path, humaneval_archive: Path, mbpp_archive: Path) -> None:
    """固定选题并生成任务、验证资源、来源及校验清单；重复导入应字节一致。

    四个参数都是已下载的本地路径。Git 内容按常量 commit 提取；完整 EvalPlus 发布包
    只在导入时读取，仓库仅保留选中十题的全部 base/plus 输入，不下载或安装模型 SDK。
    """
    resources: dict[str, str] = {}
    origins: dict[str, str] = {}

    def save(name: str, data: bytes, *, original: bytes | None = None) -> None:
        """保存资源及原始/适配后哈希，明确记录路径改写而不伪装成未修改原题。"""
        _write(ROOT / name, data)
        resources[name] = _digest(data)
        if original is not None:
            origins[name] = _digest(original)

    for source, revision, project, license_name in (
        (terminal_source, TB_REVISION, "terminal_bench", "LICENSE"),
        (evalplus_source, EP_REVISION, "evalplus", "LICENSE"),
    ):
        save(f"licenses/{project}.txt", _blob(source, revision, license_name))
    # 基础数据的许可不由增强框架覆盖；静态署名文件也纳入完整性检查。
    for name in ("human_eval.txt", "mbpp-notice.md"):
        save("licenses/" + name, (ROOT / "licenses" / name).read_bytes())
    for name in ("__init__.py", "config.py", "eval/__init__.py", "eval/utils.py", "eval/_special_oracle.py"):
        save("vendor/evalplus/" + name, _blob(evalplus_source, EP_REVISION, "evalplus/" + name))

    cases: dict[str, dict[str, object]] = {}
    terminal_tasks: list[dict[str, object]] = []
    artifacts = {"regex-log": ["regex.txt"], "log-summary-date-ranges": ["summary.csv"],
                 "cancel-async-tasks": ["run.py"], "multi-source-data-merger": ["merged_users.parquet", "conflicts.json"]}
    for name in TB_TASKS:
        key = "tb2-" + name
        original = _blob(terminal_source, TB_REVISION, f"{name}/instruction.md")
        instruction = _adapt(original).decode() + "\n请实际生成要求的文件并自行验证，不要只在回答里描述方案。输入文件只读，不得修改。"
        case: dict[str, object] = {"family": "terminal_bench", "source_id": name, "revision": TB_REVISION,
                                  "artifacts": artifacts[name], "timeout": 90,
                                  "instruction_sha256": _digest(instruction.encode())}
        names = subprocess.check_output(["git", "-C", str(terminal_source), "ls-tree", "-r", "--name-only", TB_REVISION, name], text=True).splitlines()
        for source_name in names:
            relative = source_name.removeprefix(name + "/")
            if relative.startswith(("tests/", "solution/", "environment/data/")) or relative in ("environment/log_generator_deterministic.py", "instruction.md", "task.toml", "environment/Dockerfile"):
                data = _blob(terminal_source, TB_REVISION, source_name)
                adapted = _adapt(data) if relative.endswith((".py", ".sh", ".md")) else data
                if name == "cancel-async-tasks" and relative == "tests/test_outputs.py":
                    # 不改变原断言或取消后时限；只将启动后的 SIGINT 与解释器导入阶段分离。
                    adapted = b"from benchmarks.readiness import wait_for_started\n" + adapted
                    adapted = adapted.replace(b"time.sleep(0.5)", b"prefix = wait_for_started(proc)")
                    adapted = adapted.replace(b"stdout = stdout.decode", b"stdout = (prefix + stdout).decode")
                if adapted != data:
                    notice = ("<!-- OMT 改编：路径重定位；运行适配详见 docs/evals-benchmark-integration.md。 -->\n"
                              if relative.endswith(".md") else
                              "# OMT 改编：路径重定位及运行适配；保留原断言，详见 docs/evals-benchmark-integration.md。\n").encode()
                    if adapted.startswith(b"#!"):
                        first, rest = adapted.split(b"\n", 1)
                        adapted = first + b"\n" + notice + rest
                    else:
                        adapted = notice + adapted
                save(f"terminal_bench/{name}/{relative}", adapted, original=data)
        terminal_tasks.append({"id": "tb2_" + name.replace("-", "_") + "_v1", "instruction": instruction,
                               "expected_output": "在本次任务目录真实生成 " + ", ".join(artifacts[name]) + "，并通过该题原始验收测试（仅路径适配）。",
                               "fresh_workspace": True, "benchmark": key, "evaluators": ["terminal_bench_tests"]})
        cases[key] = case
    _json(ROOT.parent / "tasks/terminal_bench/tasks.json", terminal_tasks)

    archives: dict[str, dict[str, str]] = {}
    for family, archive, version in (("humaneval", humaneval_archive, "v0.1.10"), ("mbpp", mbpp_archive, "v0.2.0")):
        if _digest(archive.read_bytes()) != ARCHIVE_SHA256[family]:
            raise ValueError(f"{family} 发布包 SHA-256 不匹配，未接受新的题目数据")
        archives[family] = {"version": version, "sha256": _digest(archive.read_bytes()),
                            "url": f"https://github.com/evalplus/{'humanevalplus' if family == 'humaneval' else 'mbppplus'}_release/releases/download/{version}/{'HumanEvalPlus' if family == 'humaneval' else 'MbppPlus'}.jsonl.gz"}
        with gzip.open(archive, "rt", encoding="utf-8") as stream:
            rows = [cast(dict[str, object], json.loads(line)) for line in stream if line.strip()]
        by_id = {str(row["task_id"]): row for row in rows}
        tasks: list[dict[str, object]] = []
        for number in SELECTION[family]:
            source_id = f"{'HumanEval' if family == 'humaneval' else 'Mbpp'}/{number}"
            row = by_id[source_id]
            key = f"{family}-plus-{number}"
            instruction = ("在本次任务目录创建 solution.py，按以下原始题意实现函数。保留原函数名称和参数约定，"
                           + "允许标准库；导入模块时不要执行示例或打印结果。请实际保存并自行验证文件。\n\n" + str(row["prompt"]))
            relative = f"evalplus/{key}.json"
            _json(ROOT / relative, row)
            resources[relative] = _digest((ROOT / relative).read_bytes())
            cases[key] = {"family": family, "source_id": source_id, "revision": version, "data": relative,
                          "entry_point": row["entry_point"], "artifacts": ["solution.py"], "timeout": 150,
                          "instruction_sha256": _digest(instruction.encode())}
            tasks.append({"id": f"{family}_plus_{number}_{version.replace('.', '_')}", "instruction": instruction,
                          "expected_output": f"solution.py 实现 {row['entry_point']}，通过 {source_id} 的全部原始与扩展测试，不要求与参考实现代码相同。",
                          "fresh_workspace": True, "benchmark": key, "evaluators": ["evalplus_tests"]})
        _json(ROOT.parent / f"tasks/{family}_plus/tasks.json", tasks)
    _json(ROOT / "manifest.json", {"schema_version": 1, "adapted": True, "cases": cases,
                                    "resources": resources, "original_sha256": origins, "archives": archives,
                                    "source_revisions": {"terminal_bench": TB_REVISION, "evalplus": EP_REVISION}})


def main() -> None:
    """显式读取本地上游路径；不隐式联网或覆盖其他题目。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("terminal-source", "evalplus-source", "humaneval-archive", "mbpp-archive"):
        _ = parser.add_argument("--" + name, required=True, type=Path)
    class Arguments(argparse.Namespace):
        """四个显式本地路径；required 选项必须由命令行提供。"""

        terminal_source: Path = Path()
        evalplus_source: Path = Path()
        humaneval_archive: Path = Path()
        mbpp_archive: Path = Path()

    args = parser.parse_args(namespace=Arguments())
    build(args.terminal_source, args.evalplus_source, args.humaneval_archive, args.mbpp_archive)


if __name__ == "__main__":
    main()
