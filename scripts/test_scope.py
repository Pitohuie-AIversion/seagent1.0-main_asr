"""Pytest classification and inventory for the maintained dialogue sources."""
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


@lru_cache(maxsize=1)
def human_report_nodes():
    reports = yaml.safe_load((REGISTER.parent / "human_reports/cases.yaml").read_text(encoding="utf-8"))
    nodes = set()
    if not reports:
        raise pytest.UsageError("人工反馈清单为空")
    for report_id, report in reports.items():
        if not all(report.get(key) for key in ("source", "input", "observed", "expected", "nodes")):
            raise pytest.UsageError(f"{report_id} 缺少现场来源、输入、实际表现、预期或回放节点")
        for path in report.get("evidence", []):
            if not (ROOT / path).is_file():
                raise pytest.UsageError(f"{report_id} 缺少现场证据：{path}")
        nodes.update(report["nodes"])
    return nodes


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
            raise pytest.UsageError(f"未识别的旧场景文件：{path}")
        if len(ids) != len(set(ids)) or set(ids) != expected:
            raise pytest.UsageError(f"旧场景清单和数据不一致：{path} {sorted(expected ^ set(ids))}")


def pytest_addoption(parser):
    parser.addoption("--check-human-reports", action="store_true", help="Require all registered human report nodes in this collection")
    parser.addoption("--scope-report", metavar="PATH", help="Write the classification of collected test cases as TSV")


def pytest_configure(config):
    for mark, description in {
        "system_function": "系统功能、协议和数据契约",
        "human_report": "用户亲自试出并要求修复的问题，第一优先级",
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
    human_nodes = human_report_nodes()
    if config.getoption("--check-human-reports"):
        missing = human_nodes.difference(item.nodeid for item in items)
        if missing:
            raise pytest.UsageError(f"人工反馈缺少回归节点：{sorted(missing)}")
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
        reported = item.nodeid in human_nodes
        if purpose == "system":
            item.add_marker("system_function")
            if path in excel_modules or path.endswith(("test_excel_boundaries.py", "test_excel_20260831.py", "test_excel_branches.py")):
                item.add_marker("excel")
        else:
            item.add_marker("dialogue")
            mark = "excel" if purpose.startswith("excel:") else {"trace": "agent_trace", "legacy": "dialogue_legacy"}[purpose]
            if not (reported and purpose == "legacy"):
                item.add_marker(mark)
        if reported:
            item.add_marker("human_report")
            purpose = "human"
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
