"""Independent expectations for depth attribution, projection and conflict recovery."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
REJECTED = "别把水深设置成620米；把当前草稿的水深改成441米。其余字段保持原值。"
NATURAL = "深度别太大，三百米吧"


def generate():
    rows = []

    def add(group, text, expected, *, before=260, route="", fault="", review=False, then=None):
        rows.append(dict(id=f"DA{len(rows)+1:03}", category=group, before=before,
                         text=text, expected=expected, route=route, fault=fault, review=review, then=then))

    # Include the four original failures N01/02/03/07 with their actual draft states.
    expressions = [
        (NATURAL, 300), ("深度别太大，300米吧", 300), ("水深别太大，三百米吧", 300),
        ("水深的话，300米就行", 300), ("作业水深呢，先按300米来", 300),
        ("水深这个参数，填三百米", 300), ("水深这项，填 315 米吧", 315),
        ("作业深度，按320米来", 320), ("水深嘛，三百二十米就好", 320),
        ("深度呢, 先用325m", 325), ("水深，定为330米", 330),
        ("水深的话，就用 0.35 公里", 350), ("水深别太大，280米就够了", 280),
        ("作业水深这个参数，设为290米吧", 290), ("深度别太深，二百五十米", 250),
        ("水深，按0.32千米就行", 320), ("水深呢，填入305.5米", 305.5),
        ("请把水深，设置为310米", 310), ("深度这项，300 米就可以了", 300),
        ("水深先按三百米来", 300),
    ]
    for before in (None, 260):
        for text, value in expressions:
            add("自然口语", text, value, before=before)

    edits = [
        (REJECTED, 441), ("不要把水深改成610米，实际改成410米", 410),
        ("别把水深设为590米，水深改为390米", 390),
        ("水深我刚才说错了，改成315米", 315), ("作业水深有误，实际是330米", 330),
        ("水深260米不对，改成三百米", 300), ("水深260米说错了，应该是280米", 280),
        ("水深我填错了，重新设置为0.31公里", 310), ("深度报错了，改为325米", 325),
        ("水深写错了，正确的是320米", 320), ("水深从260米改为275米", 275),
        ("水深改成310米，其他参数不变", 310), ("请将水深调整为两百米", 200),
        ("把当前草稿的水深改成398米", 398), ("深度刚才说错了，实际是350米", 350),
    ]
    for text, m in edits:
        for follow in (None, m + 12):
            add("纠错与连续修改", text, m, then=follow)

    for i, label in enumerate(("管线长度", "管缆长度", "管道长度", "电缆长度", "距离", "航程", "距海底",
                               "离海底", "高度", "间距", "直径", "宽度", "管径", "作业距离", "离底高度")):
        other = f"{label}{500+i}米"
        good = f"深度别太大，{310+i}米吧"
        add("多长度归属", good+"，"+other if i % 2 else other+"，"+good, 310+i)
        add("多长度归属", "水深暂时不改，"+other if i % 2 else "深度别太大，"+other, 260)

    holds = (
        "水深暂时不改，管缆长300米", "深度别太大，管缆长度三百米", "水深别改，300米只是参考",
        "不要把水深改成300米", "水深改成300米，先别动", "水深别太大，300米吧，暂时别改",
        "如果水深是300米会怎么样？", "假设水深300米，可以执行吗？", "例如水深300米",
        "同事说“水深改为300米”", "水深只是举例，300米", "深度300米，仅供参考",
        "水深最多300米", "深度至少300米", "水深不超过300米", "水深暂不修改，距离海底300米",
        "水深300米还是400米？", "水深300米到400米", "水深，300米或者400米", "深度大概三百米左右",
        "水深300米，可以吗？", "深度别太大，300米合适吗？", "水深别太大，三百米吧？",
        "深度别太大。三百米吧", "深度别太大；三百米吧", "水深呢，管缆长度500米，三百米吧",
        "水深待定，航程300米", "水深不变，离底高度300米", "深度别太大，300米，400米",
        "深度的话，先别改，三百米吧",
    )
    for text in holds:
        add("否定与查询", text, 260)

    for text, m in [(NATURAL, 300), ("水深这个参数，填三百米", 300), (REJECTED, 441),
                    ("水深260米不对，应该是321米", 321), ("水深暂时不改，管缆长度500米", 260),
                    ("深度别太大，管缆长度300米", 260)]:
        for route in ("write", "partial", "second", "read", "clarify"):
            add("分句选择", text, m, route=route)

    for text, m in [(NATURAL, 300), ("水深有误，实际是320米", 320)]:
        for fault in ("omit", "echo", "echo_correct", "string", "bare", "wrong", "duplicate",
                      "unit", "number", "raw_conflict"):
            conflict = fault in {"wrong", "duplicate", "unit", "number", "raw_conflict"}
            # A conversational suggestion needs positive model corroboration.
            review = conflict or (text == NATURAL and fault in {"omit", "echo"})
            add("模型候选故障", text, 260 if review else m, fault=fault,
                review=review, then=m if review else None)
    return rows


def proposals(row):
    m = row["then"] or row["expected"]
    good, prior, wrong = (f"{m} 米", m), ("260米", 260), ("510米", 510)
    variants = {
        "omit": [], "echo": [prior], "echo_correct": [prior, good], "string": [(f"{m}米", str(m))],
        "bare": [(str(m), m)], "wrong": [wrong], "duplicate": [good, wrong],
        "unit": [(f"{m}英尺", m)], "number": [(f"{m}米", m + 5)], "raw_conflict": [("510米", m)],
    }
    return [dict(canonical_key="water_depth", raw_key="水深", raw_value=raw,
                 normalized_value=value, confidence=1.0) for raw, value in variants[row["fault"]]]


def steps(row):
    def step(text, expected, *, route="", fault="", review=False):
        return dict(text=text, expected={} if expected is None else {"water_depth": expected},
                    route=route, fault=fault, review=["water_depth"] if review else [])

    setup = "创建管缆巡检" + (f"，水深{row['before']}米" if row["before"] else "")
    yield step(setup, row["before"])
    yield step(row["text"], row["expected"], route=row["route"],
               fault=row["id"] if row["fault"] else "", review=row["review"])
    if row["then"]:
        yield step(f"水深改为{row['then']}米", row["then"])


def browser_cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
    assert rows == generate()
    for row in rows:
        yield dict(id=row["id"], category=row["category"], task="管缆巡检", steps=list(steps(row)))


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in generate()), encoding="utf-8")
