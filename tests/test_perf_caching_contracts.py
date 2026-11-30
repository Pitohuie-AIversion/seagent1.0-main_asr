"""Contracts for performance caching: EnvironmentInfo isolation/mtime reload and regex caching."""
from __future__ import annotations

import os
import yaml

from src.environment_info import EnvironmentInfo, _load_oilfield_config_cached
from src.handlers.extraction.explicit_value_grounding import (
    _compile_cable_selection_patterns,
    _compile_field_edit_paused_re,
    _field_edit_is_paused,
    _ground_cable_type,
    _ground_water_depth,
    explicit_cable_selection,
)
from src.temporal.temporal_parser import TemporalParser


def test_environment_info_mutation_isolation():
    """Mutating one EnvironmentInfo instance must not affect shared cache or other instances."""
    env1 = EnvironmentInfo()
    env2 = EnvironmentInfo()
    expected_fields = [dict(item) for item in env2.oil_fields]
    expected_forbidden_count = len(env2.forbidden_areas)
    expected_dvl_count = len(env2.dvl_failure_areas)

    env1.config["extra_test_key"] = "mutated"
    env1.config["oil_fields"].append({"name": "MUTATED_FIELD", "lat_range": [0, 1], "lon_range": [0, 1], "seabed_type": "hard"})
    env1.oil_fields.clear()
    env1.forbidden_areas.clear()
    env1.dvl_failure_areas.clear()

    env3 = EnvironmentInfo()
    assert "extra_test_key" not in env2.config
    assert "extra_test_key" not in env3.config
    assert env2.oil_fields == expected_fields
    assert env3.oil_fields == expected_fields
    assert len(env3.forbidden_areas) == expected_forbidden_count
    assert len(env3.dvl_failure_areas) == expected_dvl_count


def test_environment_info_mtime_invalidation(tmp_path, monkeypatch):
    """Changing oilfield.yaml mtime_ns must invalidate cache and reload new content."""
    fake_src_dir = tmp_path / "src"
    fake_cfg_dir = tmp_path / "config"
    fake_src_dir.mkdir()
    fake_cfg_dir.mkdir()
    yaml_path = fake_cfg_dir / "oilfield.yaml"

    def write_oilfield(seabed_type: str, mtime_ns: int) -> None:
        payload = {
            "oil_fields": [
                {
                    "name": "测试油田",
                    "lat_range": [10.0, 11.0],
                    "lon_range": [100.0, 101.0],
                    "seabed_type": seabed_type,
                }
            ],
            "forbidden_areas": [],
            "dvl_bottom_lock_failure_areas": [],
        }
        yaml_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
        os.utime(yaml_path, ns=(mtime_ns, mtime_ns))

    monkeypatch.setattr("src.environment_info.__file__", str(fake_src_dir / "environment_info.py"))
    _load_oilfield_config_cached.cache_clear()

    t1 = 1_700_000_000_000_000_000
    write_oilfield("soft", t1)
    env_a = EnvironmentInfo()
    env_b = EnvironmentInfo()
    assert env_a.get_physical_seabed_type(10.5, 100.5) == "soft"
    assert env_b.get_physical_seabed_type(10.5, 100.5) == "soft"
    info_after_hit = _load_oilfield_config_cached.cache_info()
    assert info_after_hit.hits >= 1
    assert info_after_hit.misses >= 1

    # Bump mtime_ns and change content -> cache must miss and reload updated seabed_type
    t2 = t1 + 2_000_000_000
    write_oilfield("hard", t2)
    env_c = EnvironmentInfo()
    assert env_c.get_physical_seabed_type(10.5, 100.5) == "hard"
    assert _load_oilfield_config_cached.cache_info().misses >= info_after_hit.misses + 1


def test_explicit_value_grounding_repeated_calls_and_caching():
    """Repeated explicit_value_grounding calls must keep exact semantics and reuse compiled patterns."""
    _compile_cable_selection_patterns.cache_clear()
    _compile_field_edit_paused_re.cache_clear()

    # 1. explicit_cable_selection
    for _ in range(2):
        assert explicit_cable_selection("管缆类型为电力电缆", "电力电缆") is True
        assert explicit_cable_selection("选择光缆", "光缆") is True
        assert explicit_cable_selection("1小时后开始 持续2小时 海缆", "海缆") is True
        assert explicit_cable_selection("不要用电力电缆", "电力电缆") is False
        assert explicit_cable_selection("电力电缆和光缆哪个好", "电力电缆") is False

    assert _compile_cable_selection_patterns.cache_info().hits >= 3

    # 2. _ground_cable_type
    allowed_cables = ["海底油气管道", "电力电缆", "光纤通信缆"]
    cable_cases = [
        ("管缆类型为电力电缆", "电力电缆"),
        ("那帮我安排海底油气管道巡检吧", "海底油气管道"),
        ("光缆巡检有何风险？管缆类型为电力电缆。", "电力电缆"),
        ("不要安排海底油气管道巡检", None),
        ("海缆巡检吗？", None),
        ("之前用海底油气管道", None),
        ("如果天气不好，用电力电缆", None),
        ("海缆还是光缆", None),
    ]
    for _ in range(2):
        for msg, expected in cable_cases:
            extraction = {"slot_candidates": []}
            cands = _ground_cable_type(
                [{"canonical_key": "cable_type", "normalized_value": "海底油气管道"}] if expected is None else [],
                extraction,
                msg,
                allowed_cables,
            )
            cable_cands = [c for c in cands if c.get("canonical_key") == "cable_type"]
            if expected is None:
                assert cable_cands == [], f"Expected veto for {msg!r}, got {cable_cands}"
            else:
                assert [c["normalized_value"] for c in cable_cands] == [expected], f"Failed for {msg!r}"

    # 3. _ground_water_depth
    depth_cases = [
        ("水深300米", 300),
        ("作业水深改为1.5千米", 1500.0),
        ("昨天水深200米，现在水深改为350米", 350),
        ("水深不要改", None),
        ("水深300米可以吗？", None),
        ("水深300米，取消这个修改", None),
        ("水深300到500米", None),
        ("如果风浪大，水深改为400米", None),
    ]
    for _ in range(2):
        for msg, expected in depth_cases:
            extraction = {"slot_candidates": []}
            seed = [{"canonical_key": "water_depth", "normalized_value": 100}] if expected is None else []
            cands = _ground_water_depth(seed, extraction, msg)
            depth_cands = [c for c in cands if c.get("canonical_key") == "water_depth"]
            if expected is None:
                assert depth_cands == [], f"Expected veto for {msg!r}, got {depth_cands}"
            else:
                assert [c["normalized_value"] for c in depth_cands] == [expected], f"Failed for {msg!r}"

    # 4. _field_edit_is_paused
    for _ in range(2):
        assert _field_edit_is_paused("不要修改水深", r"(?:海水水深|作业水深|海况水深|海水深度|水深)") is True
        assert _field_edit_is_paused("水深保持不变", r"(?:海水水深|作业水深|海况水深|海水深度|水深)") is True
        assert _field_edit_is_paused("取消水深修改", r"(?:海水水深|作业水深|海况水深|海水深度|水深)") is True
        assert _field_edit_is_paused("把水深改为300米", r"(?:海水水深|作业水深|海况水深|海水深度|水深)") is False
        assert _field_edit_is_paused("不要修改机器人", r"(?:海水水深|作业水深|海况水深|海水深度|水深)") is False

    assert _compile_field_edit_paused_re.cache_info().hits >= 5


def test_temporal_parser_repeated_pause_and_cancellation_checks():
    """Repeated _time_edits_are_paused and _cancelled_time_targets calls preserve exact semantics."""
    paused_positive = [
        "不要修改任务时间",
        "本轮时间参数不要改了",
        "这次只讨论时间配置",
        "请暂时不要调整起止时间",
    ]
    paused_negative = [
        "把开始时间改为明天上午九点",
        "不要修改水深",
        "取消开始时间",
        "任务时间从明天上午9点开始",
    ]
    for _ in range(3):
        for msg in paused_positive:
            assert TemporalParser._time_edits_are_paused(msg) is True, f"Expected paused for {msg!r}"
        for msg in paused_negative:
            assert TemporalParser._time_edits_are_paused(msg) is False, f"Unexpected paused for {msg!r}"

    cancel_cases = [
        ("取消开始时间", {"start_time"}),
        ("撤销结束时间和持续时长", {"end_time", "duration"}),
        ("把开始时间改为明天九点，取消这个修改", {"start_time"}),
        ("不要取消开始时间", set()),
        ("取消开始时间吗？", set()),
        ("明天上午九点开始，持续两小时", set()),
        ("如果取消开始时间会怎样", set()),
    ]
    for _ in range(3):
        for msg, expected in cancel_cases:
            assert TemporalParser._cancelled_time_targets(msg) == expected, f"Mismatch for {msg!r}"
