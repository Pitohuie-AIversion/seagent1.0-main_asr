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


def generate():
    rows = []

    def add(category, start, text, expected, kind, fault="", confirm=""):
        rows.append(dict(id=f"DH{len(rows)+1:03}", category=category, start=start,
                         text=text, expected=expected, kind=kind, fault=fault, confirm=confirm))

    for start in (260, 275, 310, 360):
        for text in ("深度别太大，三百米吧", "深度别太大，300米吧", "水深别太大，三百米吧", "水深改为300米"):
            add("历史口语与对照", start, text, 300, "edit")
    for value in (281, 300, 315, 420):
        for text in ("水深改成{}米，再推荐一台设备", "请把水深设为{}米。顺便推荐机器人。",
                     "把当前草稿的水深改为{}米；请推荐一个机号", "水深调整为{}米，推荐一下设备。"):
            add("修改并请求机号", 260, text.format(value), value, "edit_menu")
    for start in (245, 300, 410):
        for text in ("推荐一台设备", "请推荐一个机号。", "推荐一下机器人", "帮我推荐合适的设备"):
            add("只读机号列表", start, text, start, "menu")
    for start in (240, 270, 305, 380):
        for name, label, value in (("family", "系列", FAMILY), ("model", "型号", MODEL)):
            for pattern in ("从合法{}中只推荐一个，偏好{}。", "请按{}偏好推荐，优先考虑{}。", "只给出{}建议，偏好{}。"):
                add("明确推荐", start, pattern.format(label, value), start, name, name)
    for value in (275, 315, 341, 420, 430, 441):
        for name, label, choice in (("family", "系列", FAMILY), ("model", "型号", MODEL)):
            text = f"把当前草稿的水深改成{value}米。顺便推荐一种{label}并优先考虑{choice}。"
            add("修改并询问系列或型号", 260, text, value, "edit_"+name, "mixed_"+name)
    for value in (275, 300, 345, 410):
        for suffix in ("谢谢。", "麻烦了。"):
            add("错误追加推荐", 260, f"把当前草稿的水深改为{value}米。{suffix}", value, "edit", "spurious")
    for start in (220, 260, 330, 400):
        for confirm in ("那就按你刚才推荐的选", "确认采用该选择"):
            add("刷新后接受推荐", start, f"从候选系列中只推荐一个，优先考虑{FAMILY}。", start,
                "family", "family", confirm)
    for value in (275, 300, 315, 410):
        add("多候选待澄清", 260, f"把当前草稿的水深改成{value}米。顺便推荐一种型号。", value,
            "edit_ambiguous", "mixed_ambiguous")
        add("多候选待澄清", value, "请从合法型号中推荐一种。", value, "ambiguous", "ambiguous")
    return rows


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


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in generate()), encoding="utf-8")


def browser_cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
    assert rows == generate()
    for row in rows:
        yield dict(row, task="管缆巡检", steps=[
            dict(text=text, fault="", review=[], kind=kind, route="hint-"+fault if fault else "",
                 expected={"water_depth": row["start"] if kind == "start" else row["expected"]})
            for text, fault, kind in steps(row)
        ])
