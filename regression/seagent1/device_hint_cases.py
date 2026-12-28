"""Fixed scenarios shared by deterministic tests and the isolated Chromium replay."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
FAMILY = "观察级深海机器人"
MODEL = FAMILY + " 75HP"
FIELDS = ("equipment_class", "equipment_family", "equipment_type", "equipment_unit_id", "equipment_name")


def plan(name):
    """Inject only the planner decision, after a real model call in Chromium."""
    if name == "accept":
        return dict(operation="WRITE", relation="recommend", subject_type="device_family", subject_text=FAMILY)
    read = dict(operation="READ", relation="recommend", query_intent="DEVICE_CAPABILITY",
                subject_type="device_family" if name in ("family", "mixed_family") else "device",
                source_policy="project_kb")
    if name.startswith("mixed_") or name == "spurious":
        return dict(operation="WRITE", request_scope="mixed", write_segments=[1],
                    read_followup=dict(read, read_segments=[2]))
    return read


def steps(row):
    yield f"创建管缆巡检，水深{row['start']}米", "", "start"
    yield row["text"], row["fault"], row["kind"]
    if row["confirm"]:
        yield row["confirm"], "accept", "accept"


def check(reply, state, version, row, kind, previous):
    expected = row["start"] if kind == "start" else row["expected"]
    assert state.get("water_depth") == expected and state.get("task_type_key") == "pipeline_inspection", state
    assert not any(s in reply for s in ("尚未写入任务", "本轮未写入任务", "本轮未修改草稿", "本轮没有任务字段")), reply
    if kind == "accept":
        assert state.get("equipment_family") == FAMILY and state.get("equipment_type") == MODEL, state
        assert version == previous + 1 and FAMILY in reply, reply
        return
    assert not any(state.get(k) for k in FIELDS), state
    if kind == "start":
        return
    assert version == previous + int(kind.startswith("edit")), (version, previous, reply)
    if kind.startswith("edit"):
        assert "已记录" in reply and str(expected) in reply, reply
    else:
        assert "已记录" not in reply, reply
    if kind.endswith("menu"):
        assert "可供确认的设备编号" in reply and "未修改设备" in reply, reply
    elif kind.endswith("ambiguous"):
        assert "请补充偏好" in reply and "未修改设备型号" in reply, reply
        assert MODEL in reply and "150HP" in reply and "324CC" in reply, reply
        assert "确认采用" not in reply and "明确推荐" not in reply, reply
    elif kind.endswith(("family", "model")):
        label, value = ("机器人系列", FAMILY) if kind.endswith("family") else ("设备型号", MODEL)
        assert f"明确推荐{label}【{value}】" in reply and f"未修改{label}" in reply, reply
        assert "确认采用该选择" in reply, reply
    else:
        assert not any(s in reply for s in ("推荐", "可供确认的设备编号", "补充偏好")), reply


def browser_cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]

    for row in rows:
        yield dict(row, task="管缆巡检", steps=[
            dict(text=text, fault="", review=[], kind=kind, route="hint-"+fault if fault else "",
                 expected={"water_depth": row["start"] if kind == "start" else row["expected"]})
            for text, fault, kind in steps(row)
        ])
