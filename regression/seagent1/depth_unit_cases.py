"""Frozen inputs and independent oracles for single-clause depth measurements."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
SETUP = "创建管缆巡检，水深260米"


def generate():
    rows = []

    def add(group, text, metres, raw, normalized, *, inject=False, reject=False):
        rows.append(dict(id=f"DU{len(rows)+1:03}", category=group, text=text,
                         expected=260 if reject else metres, source_metres=metres,
                         raw=raw, normalized=normalized, inject=inject, review=reject))

    formatting = [
        ("如果有当前草稿，请只改水深为440米；如果没有请告诉我，先不新建。620米是举例。", 440),
        ("把当前草稿的水深改成432米。顺便查一下还缺哪些字段。", 432),
        ("别把水深设置成620米；把当前草稿的水深改成441米。其余字段保持原值。", 441),
        ("请只改水深为315米。", 315), ("把当前草稿的水深改为316 米", 316),
        ("请将水深改为 317米", 317), ("水深改成318  米。", 318), ("水深：319米", 319),
        ("水深: 320 m", 320), ("作业水深为321 M", 321), ("水深改为322.00米", 322),
        ("作业水深设置为 323.50 米", 323.5), ("水深改成324m！", 324), ("水深调整为325 M。", 325),
        ("水深改为326米，其他不变。", 326), ("水深改为327 米；其他条件不变", 327),
        ("请把水深改为328　米。", 328), ("请设置水深为329米", 329), ("水深 330 米", 330),
        ("把水深调整为331m", 331), ("请只改水深为332.25米", 332.25),
        ("请把当前草稿的水深改为333 M。", 333), ("请只改水深为334.0 米", 334),
        ("把当前草稿的水深改成335米。", 335),
    ]
    for text, m in formatting:
        add("空格与标点", text, m, f"{m} 米", m)

    conversions = [
        ("三百米", 300), ("三百零五米", 305), ("两百八十米", 280), ("四百二十米", 420),
        ("三百二十一米", 321), ("一百八十米", 180), ("五百米", 500), ("九十米", 90),
        ("0.3公里", 300), ("0.35千米", 350), ("0.45 km", 450), ("0.38KM", 380),
        ("0.125 千米", 125), ("0.275公里", 275), ("0.425 km", 425), ("0.5 KM", 500),
        ("1000英尺", 304.8), ("500 ft", 152.4), ("200 feet", 60.96), ("1500英尺", 457.2),
        ("250 FT", 76.2), ("100 feet", 30.48), ("750 ft", 228.6), ("1250英尺", 381),
    ]
    for token, m in conversions:
        add("数字与单位换算", f"把水深改为{token}", m, token, m)

    conflicts = [
        ("1300米", 1300, "300米", 300), ("310米", 310, "10米", 10),
        ("301米", 301, "30米", 30), ("320.5米", 320.5, "5米", 5),
        ("300.75米", 300.75, "75米", 75), ("310.1米", 310.1, "310米", 310),
        ("三百二十米", 320, "二十米", 20), ("一千三百米", 1300, "三百米", 300),
        ("300米", 300, "300英尺", 91.44), ("300米", 300, "300ft", 300),
        ("0.3公里", 300, "0.3公里", 0.3), ("0.41km", 410, "0.41米", 410),
        ("500英尺", 152.4, "500英尺", 500), ("1000 ft", 304.8, "1000米", 1000),
        ("0.4千米", 400, "400公里", 400), ("200 feet", 60.96, "200m", 60.96),
        ("340米", 340, "340 米", 341), ("341米", 341, "340米", 341),
        ("342米", 342, "350", 350), ("343米", 343, "343米", "334"),
        ("344米", 344, "344米", True), ("345米", 345, "345米", "NaN"),
        ("346米", 346, "346米", -346), ("347米", 347, "347米", "3470米"),
    ]
    for token, m, raw, value in conflicts:
        add("错误数值与单位", f"把当前草稿的水深改成{token}。", m, raw, value, inject=True, reject=True)

    variants = [
        ("440米", 440, "440 米", 440), ("432 米", 432, "432米", "432"),
        ("441米", 441, "441  米", 441.0), ("320米", 320, "320m", "320.00"),
        ("321m", 321, "321 M", 321), ("322 M", 322, "322米", "322 米"),
        ("323米", 323, "323.0米", 323), ("324.50 米", 324.5, "324.5m", "324.50"),
        ("三百米", 300, "300米", 300), ("三百零五米", 305, "305", "305"),
        ("360米", 360, "三百六十米", 360), ("两百米", 200, "200 m", 200),
        ("0.31公里", 310, "310米", 310), ("0.4千米", 400, "0.4 km", 400),
        ("0.45km", 450, "450 m", "450米"), ("0.5 KM", 500, "500", 500),
        ("500米", 500, "0.5公里", 500), ("300米", 300, "0.3km", "0.3千米"),
        ("1000英尺", 304.8, "304.8米", 304.8), ("500 ft", 152.4, "500英尺", 152.4),
        ("250 Feet", 76.2, "250 ft", "76.2"), ("381米", 381, "1250英尺", 381),
        ("329米", 329, 329, "329"), ("330米", 330, "330", 330.0),
    ]
    for token, m, raw, value in variants:
        add("模型格式变化", f"请只改水深为{token}。", m, raw, value, inject=True)
    return rows


def proposal(case):
    return dict(raw_key="水深", canonical_key="water_depth", raw_value=case["raw"],
                normalized_value=case["normalized"], confidence=1.0)


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in generate()), encoding="utf-8")


def browser_cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
    assert rows == generate()
    for case in rows:
        yield dict(id=case["id"], category=case["category"], task="管缆巡检", steps=[
            dict(text=SETUP, expected={"water_depth": 260}, fault="", review=[]),
            dict(text=case["text"], expected={"water_depth": case["expected"]},
                 fault=case["id"] if case["inject"] else "", review=["water_depth"] if case["review"] else []),
        ])
