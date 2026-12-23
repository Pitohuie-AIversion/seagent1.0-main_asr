"""Freeze expected business facts independently from the recovery mechanism."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
START = "创建管缆巡检，水深260米"
NEWER = "水深改为350米"
FAULTS = ("process", "snapshot", "persist", "ack")
ROLLBACK = FAULTS[:3]


def generate():
    inputs = [
        ("口语水深", "深度别太大，三百米吧", 300),
        ("单位换算", "水深改为0.32千米", 320),
        ("否定与修改", "别把水深设置成620米；把当前草稿的水深改成441米。其余字段保持原值。", 441),
        ("修改并推荐", "水深改成310米，再推荐一台设备", 310),
        ("只读推荐", "推荐一台设备", 260),
        ("仅作选型条件", "水深310米，请推荐设备", 260),
        ("保持原值", "水深260米", 260),
        ("取消修改", "水深改为330米，先别改", 260),
    ]
    modes = (*FAULTS, "lost", "cold", "later", "conflict", "stale", "repeat", "lookup", "reset")
    return [dict(id=f"CR{i*len(inputs)+j:03}", category=group, text=text, depth=value, mode=mode)
            for i, mode in enumerate(modes) for j, (group, text, value) in enumerate(inputs, 1)]


def cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
    assert rows == generate() and len(rows) == 96
    return rows


def verify(row, result, initial):
    version = initial["ui_state"]["slot_version"]
    changed = row["depth"] != 260
    fields = dict(initial["collected"], water_depth=row["depth"])
    assert result["collected"] == fields, result["collected"]
    assert result["ui_state"]["slot_version"] == version + changed, result["reply"]
    receipt = result["turn_result"]
    assert receipt and receipt["request_id"] == result["request_id"], receipt
    assert receipt["reply"] == result["reply"]
    assert receipt["version_before"] == version and receipt["version_after"] == version + changed
    assert receipt["committed"] == ({"water_depth": row["depth"]} if changed else {})
    assert ("已记录" in result["reply"]) == changed and "尚未写入任务" not in result["reply"]
    if "推荐" in row["text"]:
        assert "未修改设备" in result["reply"]
    assert not result["done"] and not result["newly_archived"]


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in generate()), encoding="utf-8")
