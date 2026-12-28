"""pytest 全局引导：在收集测试模块前隔离所有运行产物。"""

import os

import pytest

from tests.runtime_isolation import configure_test_artifact_paths


pytest_plugins = ["scripts.test_scope"]


os.environ["DISABLE_HOT_RELOAD"] = "1"
TEST_RESULT_ROOT = configure_test_artifact_paths()


@pytest.fixture(autouse=True)
def isolate_simulated_clock(monkeypatch):
    from src import simulated_time

    monkeypatch.setattr(simulated_time, "_simulated_time", simulated_time.SimulatedTime())
