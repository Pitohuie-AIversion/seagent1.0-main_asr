"""Frozen intake challenge set. Expectations are independent of production parsers."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
TREE = "采油树控制面板插入"
TASKS = (TREE, "采油树控制面板拔出", "管缆巡检", "管缆埋设")
ORIGINAL = TREE + "，陵水17-2气田井口B07，机器人编号WROV-250-001，作业水深1.2千米。"
UNITS = ("WROV-250-001", "WROV-250-001", "OBSROV-75-001", "CRAWLER-1600-001")
CABLES = ("电力电缆", "海底油气管道", "光纤通信缆")


def form(n):
    i, j = n % 4, n // 4
    task = TASKS[i]
    depth = 210 + j * 3 + i
    value = (f"{depth}米", f"{depth} m", f"{depth/1000:.3f}千米", f"{depth} 米")[j % 4]
    expected = dict(task_type=task, water_depth=depth)
    fields = [("水深", "作业水深为", "水深：", "作业水深是")[j % 4] + value]
    if i < 2:
        well = f"{'BCD'[j%3]}{j%47+1:02}"
        fields.append(("井口", "井口编号", "井口编号为", "井口：")[j%4] + well)
        expected.update(wellhead_id=well)
    else:
        cable = CABLES[j%3]
        fields.append(("管缆类型", "管缆类型为", "管缆类型：")[j%3] + cable)
        expected.update(cable_type=cable)
    if j % 3 != 1:
        fields.append(("机器人编号", "具体机器人编号为", "设备编号：")[j%3]+UNITS[i])
        expected.update(equipment_unit_id=UNITS[i])
    if j % 2:
        fields.reverse()
    title = (task, "任务类型："+task, task+"任务", "作业类型为"+task, task)[j%5]
    fields.insert((0, 0, 1, len(fields), 0)[j%5], title)
    return ("，", "；", ", ", "\n", "。", "; ")[j%6].join(fields) + "。", expected


def generate():
    rows = []

    def add(group, text, expected, fault="", setup=None):
        rows.append(dict(id=f"I{len(rows)+1:03}", category=group, text=text, expected=expected,
                         fault=fault, setup=setup))

    add("INT-15 原句", ORIGINAL, dict(task_type=TREE, water_depth=1200, wellhead_id="B07",
                                  equipment_unit_id=UNITS[0]))
    for i in range(1, 200):
        text, expected = form(i)
        add("采油树报参" if i%4 < 2 else "管缆报参", text, expected)
    groups = {
        "只读咨询": ["是否可行？", "请评估风险", "只咨询", "合适吗？", "请解释一下", "需要什么工具？",
                 "能不能做", "有哪些风险", "请问是否合理", "可以吗"],
        "否定与延后": ["先别安排", "不要创建任务", "不需要建单", "暂不写入", "先不登记", "请勿操作，禁止创建",
                   "等我确认再建", "等领导批准", "暂缓执行", "不用保存"],
        "示例与转述": ["仅作示例", "以上只是转述", "仅供参考", "这是历史记录", "仅供讨论",
                   "这是昨天的记录", "以上仅作假设", "以上为原话", "这是复盘材料", "仅作参考"],
        "带前置限定": ["请问，", "只咨询，", "请评估，", "不要创建，", "暂缓，",
                    "仅供讨论，", "等我确认，", "禁止创建，", "请比较，", "暂不安排，"],
    }
    for group, phrases in groups.items():
        for phrase in phrases:
            for _ in range(4):
                text, _ = form(len(rows))
                add(group, phrase+text if group == "带前置限定" else text+phrase, {})
    for j in range(40):
        first, fields = form(j+380)
        other, _ = form(600+(j ^ (1 if j < 8 else 2)))
        if j < 20:
            add("已有草稿防串写", other, fields, setup=first)
        else:
            add("多任务防误选", first+"另外安排"+TASKS[(j+1)%4]+"，水深220米。", fields, setup=first)
    for fault in ("clarify", "read", "reported", "partial", "control", "invalid", "timeout", "low"):
        for _ in range(10):
            text, expected = form(len(rows)+420)
            add("故障注入·漏建", text, expected, fault)
    for j in range(20):
        text, _ = form(960+j)
        add("故障注入·误建", text+("只咨询", "禁止创建", "仅供参考", "等我确认再建")[j%4],
            {}, "write" if j<10 else "project")
    assert len(rows) == len({x["text"] for x in rows}) == 500
    return rows


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(row, ensure_ascii=False)+"\n" for row in generate()), encoding="utf-8")
