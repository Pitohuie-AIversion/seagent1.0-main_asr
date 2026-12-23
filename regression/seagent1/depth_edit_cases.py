"""Frozen draft edits. Expected metres are specified independently of the parser."""
import json
import re
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
SETUP = "建一条管缆巡检草稿，水深300米，机器人编号OBSROV-75-001，携带多波束声呐系统。"


def generate():
    rows = []

    def add(category, message, expected, *, fault="", previous=300, review=False, follow=None):
        rows.append(dict(id=f"WD{len(rows)+1:03}", category=category, text=message,
                         before=previous, expected=expected, fault=fault, review=review, follow=follow))

    for verb in ("改为", "改成", "调整为", "设置为", "设为", "："):
        for n in range(311, 316):
            add("直接赋值", f"作业水深{verb}{n}米。", n)

    corrections = (
        "水深我刚才报错了，改成 {} 米，其他条件按原来的记。",
        "水深刚才说错了，应该是{}米", "水深300米说错了，改为{}米",
        "水深报错了，实际是{}米", "作业水深填错了，请调整为{}米",
        "水深我说错了，正确的是{}米", "水深有误，改成{}米，其他不变",
        "水深，改为{}米", "水深之前报错了，重新设置为{}米", "水深300米不对，应该是{}米",
    )
    for text in corrections:
        for n in range(320, 324):
            add("跨分句纠错", text.format(n), n)

    for i, name in enumerate(("管线长度", "管缆长度", "航程", "距海底", "管径", "作业距离",
                              "离海底", "高度", "宽度", "间距")):
        other = f"{name}{500+i}米"
        for text, expected in (
            (f"水深我刚才报错了，改成 320 米，{other}。", 320),
            (f"{other}，把水深改为321米", 321),
            (f"水深322米，{other}", 322),
            (f"水深不变，{other}", 300),
            (f"{other}，水深暂不修改", 300),
        ):
            add("多值归属", text, expected)

    for template in (
        "假如水深改成{}米，能执行吗？", "水深改为{}米，先别改", "例如水深{}米",
        "同事说“水深改成{}米”", "水深是{}米还是450米？", "不要把水深改为{}米",
        "水深我报错了，改成{}米可以吗？", "水深我报错了，改成{}米，暂不修改",
        "水深{}米至420米", "水深我刚才报错了，改成{}米或者400米",
    ):
        for n in range(341, 344):
            add("禁止写入", template.format(n), 300)

    for literal, metres in (
        ("0.32千米", 320), ("0.36 公里", 360), ("0.38km", 380), ("1000英尺", 304.8),
        ("500 ft", 152.4), ("200 feet", 60.96), ("三百二十米", 320), ("260.5米", 260.5),
        ("318 m", 318), ("0.26 KM", 260),
    ):
        for prefix in ("把水深改为", "水深我说错了，改成", "作业水深调整为"):
            add("单位换算", prefix + literal, metres)

    for fault in ("omit", "bare", "string", "echo", "echo_and_correct", "wrong", "duplicate", "length"):
        for n in range(320, 325):
            blocked = fault in ("wrong", "duplicate", "length")
            text = f"水深我刚才报错了，改成 {n} 米，" + ("管线长度500米。" if fault == "length" else "其他条件按原来的记。")
            add("模型故障", text, 300 if blocked else n, fault=fault, review=blocked,
                follow=n if blocked else None)

    for i in range(20):
        add("恢复后连续修改", f"水深{280+i}米说错了，应该是{360+i}米",
            360+i, previous=280+i, follow=240+i)
    return rows


def proposals(case):
    """Only used by tests, after the real extractor call when running in Chromium."""
    fault = case["fault"]
    if not fault:
        return []
    n = int(re.search(r"改成 (\d+) 米", case["text"])[1])
    correct = (f"{n} 米", n)
    prior = ("300米", 300)
    wrong = ("350米", 350)
    pairs = {"omit": [], "bare": [(str(n), n)], "string": [(f"{n} 米", str(n))],
             "echo": [prior], "echo_and_correct": [prior, correct], "wrong": [wrong],
             "duplicate": [correct, wrong], "length": [("500米", 500)]}[fault]
    return [dict(raw_key="水深", canonical_key="water_depth", raw_value=raw,
                 normalized_value=value, confidence=1.0) for raw, value in pairs]


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in generate()), encoding="utf-8")
