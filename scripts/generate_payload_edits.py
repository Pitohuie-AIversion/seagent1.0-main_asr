"""Build the fixed 180-dialogue tool-list suite without using production parsers."""
import json
from collections import Counter
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "tests/fixtures/payload_edits.jsonl"
MULTI, SIDE, LASER = "多波束声呐系统", "侧扫声呐系统", "激光标尺"
PROBE, ARM = "腐蚀检测探头", "五自由度机械臂"
OBS, LIGHT, SECOND = "OBSROV-75-001", "LROV-150-001", "LROV-150-002"


def build_cases():
    rows = []
    for i in range(10):
        depth = 160 + 10 * i
        unit = (OBS, LIGHT, SECOND)[i % 3]
        a, b, c = ((MULTI, LASER, SIDE), (SIDE, PROBE, MULTI), (PROBE, LASER, MULTI),
                   (LASER, MULTI, PROBE), (MULTI, PROBE, LASER))[i % 5]
        alias = {MULTI: "多波束测深声纳", LASER: "激光测量仪", PROBE: "腐蚀探头", SIDE: "侧扫声纳"}
        join = ("和", "、", "与", "以及", "及")[i % 5]
        add = ("追加", "再加一个", "请加装", "额外带上", "同时增加")[i % 5]
        initial = ("携带", "加装", "带上", "携带工具为", "携带工具：")[i % 5]

        def step(text, items, robot=unit, words=()):
            return dict(message=text, task="pipeline_inspection", urgent=False, unit=robot,
                        depth=depth, payload=items, contains=words)

        def start(*items, robot=unit, labels=None):
            names = join.join(labels or items)
            task = ("创建管缆巡检", "先建管缆巡检草稿")[i % 2]
            return step(f"{task}，水深{depth}米，机器人编号{robot}，{initial}{names}。", items, robot)

        def case(category, *steps):
            rows.append(dict(id=f"P{len(rows)+1:03}", category=category, steps=steps,
                             reload=len(steps) > 1 and i % 2 == 0, holdout=i >= 8))

        case("首次指定多件", start(a, b))
        case("别名标准化", start(a, b, labels=[alias[a], alias[b]]))
        case("追加并保留", start(a), step(f"在已有携带工具里再加装一个{b}，{a}也保留。", [a, b]))
        case("重复追加", start(a), step(add + b, [a, b]), step("再加装" + alias[b], [a, b], words=["未变化"]))
        case("指定删除", start(a, b), step(f"把{b}从携带清单中去掉，其他照旧。", [a]))
        case("定向替换", start(a, b), step(f"携带工具把{alias[a]}换成{alias[c]}，其他不变。", [b, c]))
        case("全量重设", start(a, b), step("工具清单改为" + c + join + b, [c, b]))
        case("明确清空", start(a, b), step(("清空所有携带工具", "所有工具先取消")[i % 2], [], words=["当前携带工具：无"]))
        case("查询不写入", start(a, b), step(("现在携带了哪些工具？", "查一下当前工具清单")[i % 2], [a, b], words=[a, b]))
        case("暂缓不清空", start(a), step(("工具我稍后再选", "携带工具以后再定")[i % 2], [a], words=["未修改"]))
        case("推荐不绑定", start(a), step("帮我推荐合适的工具。", [a], words=["未修改"]))
        case("模糊名称澄清", start(b), step(add + ("声呐" if i % 2 else "声纳"), [b], words=["明确", MULTI, SIDE]))
        case("替换失败回滚", start(a, b), step(f"把{a}换成未登记测试工具{i}。", [a, b], words=["操作失败", a]))
        case("混合增删回滚", start(a, b), step(f"去掉{a}，同时增加{c}和未登记测试探头{i}", [a, b], words=["操作失败"]))
        case("同轮换机与添加", start(a, robot=OBS), step(f"机器人换成 {LIGHT}，同时增加{ARM}。", [a, ARM], LIGHT))
        case("不兼容换机回滚", start(a, ARM, robot=LIGHT),
             step(f"机器人换成 {OBS}" + (f"，同时增加{b}" if i % 2 else ""), [a, ARM], LIGHT, [ARM, "未修改"]))
        case("换机并移除不兼容项", start(a, ARM, robot=SECOND),
             step(f"把机器人换成 {OBS}，同时去掉{ARM}。", [a], OBS))
        case("否定与假设", start(a), step((f"先别把{a}换成{b}。", f"如果增加{b}会怎么样？")[i % 2], [a]))
    assert len(rows) == len({tuple(t['message'] for t in r['steps']) for r in rows}) == 180
    assert set(Counter(r["category"] for r in rows).values()) == {10}
    return rows


if __name__ == "__main__":
    OUT.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in build_cases()), encoding="utf-8")
