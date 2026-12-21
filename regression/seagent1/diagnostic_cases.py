"""Deterministic end-to-end dialogue presentation cases with independent oracles."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
ROUTE = ("flag", "score", "analysis", "object", "claim", "code", "timeout", "malformed")
FIELD = ("bare", "percent", "nested", "prose", "action", "forged", "debug", "mixed")
TREE = "采油树控制面板插入"
PIPE = "管缆巡检"
CABLE = ("电力电缆", "光纤通信缆", "海底油气管道")


def form(n):
    depth = 230+n
    task = (PIPE, TREE, "管缆埋设", "采油树控制面板拔出")[n%4]
    fields = {"task_type": task, "water_depth": depth}
    if n%2:
        well = f"{'ABCD'[n%3]}{n%50+1:02}"
        detail = ("井口编号", "井口：", "井口编号为")[n%3]+well
        fields["wellhead_id"] = well
    else:
        detail = ("管缆类型为", "管缆类型", "管缆类型：")[n%3]+CABLE[n%3]
        fields["cable_type"] = CABLE[n%3]
    value = (f"{depth}米", f"{depth} m", f"{depth/1000:.3f}千米")[n%3]
    parts = [detail, ("水深", "作业水深为", "水深：")[n%3]+value]
    if n%5 < 2:
        parts.reverse()
    text = ("，", "；", "\n", ", ", "。")[n%5].join([task, *parts])
    return dict(text=text+"。", expected=fields, kind="write", fault="")


def generate():
    rows = []

    def add(category, *steps):
        rows.append(dict(id=f"G{len(rows)+1:03}", category=category, steps=list(steps)))

    for n in range(80):
        add("明确报参", form(n))
    for n in range(40):
        val = (91+n)/100
        row = form(100+n)
        well = f"E{n+1:02}"
        row["text"] = f"{TREE}，井口{well}，作业水深{val}米。"
        row["expected"] = dict(task_type=TREE, wellhead_id=well, water_depth=val)
        add("合法小数", row)
    for n in range(40):
        first = form(150+n)
        suffix = ("是否可行？", "仅作示例", "等我确认再建", "需要什么工具？", "请评估风险")[n%5]
        add("咨询和暂缓", dict(text=first["text"]+suffix, expected={}, kind="read", fault=""))
    for n in range(40):
        first = form(200+n)
        val = 300+n
        text = ("水深改为", "作业水深改成", "将水深设为", "把水深修改为")[n%4]+str(val)+"米。"
        add("多轮更正", first, dict(text=text, expected=dict(first["expected"], water_depth=val),
                              kind="edit", fault=""))
    for fault in ROUTE:
        for n in range(10):
            no = len(rows)+1
            text = f"第{no}组，"+("那件事呢", "之前说的那个", "再处理一下", "水深那个呢", "设备怎么处理")[n%5]+"？"
            add("路由故障", dict(text=text, expected={}, kind="clarify", fault=fault))
    for fault in FIELD:
        for _ in range(10):
            add("字段故障", dict(form(len(rows)),fault=fault))
    for n in range(40):
        first = form(440+n)
        fault = (ROUTE if n<20 else FIELD)[n%8]
        if n<20:
            text = f"第{n+1}个备选，水深这项呢？"
            step = dict(text=text, expected=first["expected"], kind="hold", fault=fault)
        else:
            val = 250+n
            step = dict(text=f"把水深改成{val}米。", expected=dict(first["expected"], water_depth=val),
                        kind="edit", fault=fault)
        add("带草稿故障", first, step)
    assert len({tuple(s["text"] for s in c["steps"]) for c in rows}) == len(rows) == 400
    return rows


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(row, ensure_ascii=False)+"\n" for row in generate()),encoding="utf-8")
