"""Pytest classification and inventory for the four maintained dialogue sources."""
from collections import Counter
from fnmatch import fnmatchcase
from functools import lru_cache
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "regression/seagent1/test_scope.yaml"
LIMIT = 100


@lru_cache(maxsize=1)
def register():
    data = yaml.safe_load(REGISTER.read_text(encoding="utf-8"))
    modules = {}
    for purpose, paths in data["modules"].items():
        for path in paths:
            if path in modules:
                raise pytest.UsageError(f"测试模块重复登记：{path}")
            modules[path] = purpose
    excel_modules = {}
    for line in REGISTER.with_name("excel_20260831.txt").read_text(encoding="utf-8").splitlines():
        row, _, _, names = line.split("|")
        for name in names.split():
            excel_modules.setdefault(f"tests/test_{name}.py", []).append(row)
    return data, modules, excel_modules


def purpose_for(path, function, case):
    data, modules, _ = register()
    overrides = data["overrides"].get(path, {})
    for purpose, patterns in overrides.items():
        if case in patterns:
            return purpose
    for purpose, patterns in overrides.items():
        if function in patterns:
            return purpose
    for purpose, patterns in overrides.items():
        if any(fnmatchcase(function, pattern) for pattern in patterns):
            return purpose
    return modules.get(path)


def validate_scenarios(data):
    """Every independently runnable language data file has a reviewed source."""
    policies = data["scenario_files"]
    actual = {p.relative_to(ROOT).as_posix() for d in (REGISTER.parent, ROOT / "tests/fixtures")
              for p in d.glob("*.jsonl")}
    listed = {p for p in policies if p.endswith(".jsonl")}
    if listed != actual:
        raise pytest.UsageError(f"场景文件清单需更新：{sorted(actual ^ listed)}")
    for path, ids in data["legacy_scenarios"].items():
        p = ROOT / path
        if p.suffix == ".yaml":
            rows = yaml.safe_load(p.read_text(encoding="utf-8"))["cases"]
            expected = {r["id"] for r in rows if r["layer"] == "intake"
                        and not any(s.lower().startswith("excel/") for s in r["source"])}
            if p.stem == "q1_q4_v1":
                expected.update(r["id"] for r in rows if r["layer"] == "e2e" and "ASR" not in r["id"])
        elif p.suffix == ".jsonl":
            expected = {json.loads(line)["id"] for line in p.read_text(encoding="utf-8").splitlines()}
        else:
            # The administrator's JSON is one continuous conversation.
            if len(json.loads(p.read_text(encoding="utf-8"))) != 12:
                raise pytest.UsageError(f"管理员基线轮数变化：{path}")
            expected = {"管理员原始多轮问答"}
        if len(ids) != len(set(ids)) or set(ids) != expected:
            raise pytest.UsageError(f"旧场景清单和数据不一致：{path} {sorted(expected ^ set(ids))}")


def pytest_addoption(parser):
    parser.addoption("--scope-report", metavar="PATH", help="Write the classification of collected test cases as TSV")


def pytest_configure(config):
    for mark, description in {
        "system_function": "系统功能、协议和数据契约",
        "dialogue": "对话行为，按实际来源复验",
        "excel": "Excel 20 项及有业务差异的衍生场景",
        "agent_trace": "来自批量试用的对话轨迹",
        "dialogue_legacy": "保留的旧对话场景，累计上限 100",
    }.items():
        config.addinivalue_line("markers", f"{mark}: {description}")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    data, _, excel_modules = register()
    report = config.getoption("--scope-report")
    if report:
        validate_scenarios(data)
    counts = Counter()
    rows = []
    for item in items:
        if not item.path.is_relative_to(ROOT):
            continue
        path = item.path.relative_to(ROOT).as_posix()
        if not path.startswith(("tests/", "regression/", "mcp/tests/")):
            continue
        purpose = purpose_for(path, getattr(item, "originalname", None) or item.name, item.name)
        if purpose is None:
            raise pytest.UsageError(f"{path} 未分类，请在 {REGISTER.name} 登记测试目的和对话来源。")
        if purpose == "system":
            item.add_marker("system_function")
            if path in excel_modules or path.endswith(("test_excel_boundaries.py", "test_excel_20260831.py", "test_excel_branches.py")):
                item.add_marker("excel")
        else:
            item.add_marker("dialogue")
            mark = "excel" if purpose.startswith("excel:") else {"trace": "agent_trace", "legacy": "dialogue_legacy"}[purpose]
            item.add_marker(mark)
        counts[purpose] += 1
        if report:
            rows.append((purpose, item.nodeid))
    fixtures = [(path, key) for path, keys in data["legacy_scenarios"].items() for key in keys]
    total = counts["legacy"] + len(fixtures)
    if total > LIMIT:
        raise pytest.UsageError(f"保留旧对话场景共 {total} 条，上限 {LIMIT}。请先合并或淘汰重复场景。")
    if report:
        lines = ["scope\tcase", *(f"{purpose}\t{node}" for purpose, node in rows)]
        lines.extend(f"legacy-scenario\t{path}#{key}" for path, key in fixtures)
        Path(report).write_text("\n".join(lines) + "\n", encoding="utf-8")
