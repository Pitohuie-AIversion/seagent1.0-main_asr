"""Deterministic inputs and independently specified SI expectations."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
TREE = "采油树控制面板插入"
PIPE = "管缆巡检"
CABLE = ("海底油气管道", "光纤通信缆", "电力电缆")
KEYS = ("water_depth", "wellhead_id", "cable_type")


def step(text, *, fault="", review=None, **fields):
    return dict(text=text, expected=fields, fault=fault, review=review or [])


def generate():
    samples = []

    def case(category, task, *turns):
        samples.append(dict(id=f"K{len(samples)+1:03}", category=category, task=task, steps=list(turns)))

    def create(task, content, **fields):
        return step(f"帮我创建{task}任务，{content}。", **fields)

    for i in range(10):
        n = 2 + i
        for raw, metres in [
            (f"{n}00米", n*100), (f"{n}01 m", n*100+1), (f"{n}02.5米", n*100+2.5),
            (f"{n/10:.1f}千米", n*100), (f"{n/10:.1f} 公里", n*100),
            (f"{n/10:.1f}km", n*100), (f"{n/10:.1f} KM", n*100),
            (f"{n}00英尺", n*30.48), (f"{n}00 ft", n*30.48), (f"{n}00 feet", n*30.48),
        ]:
            label = ("水深", "作业水深为", "水深：", "水深是", "作业水深")[i % 5]
            case("水深及单位", PIPE, create(PIPE, label+raw, water_depth=round(metres, 2)))
    for i in range(60):
        well = f"{'ABCD'[i%4]}{i+1:02}"
        label = ("井口编号", "井口编号为", "井口", "井口编号：", "井口编号是", "井口编号 ")[i%6]
        task = TREE if i % 2 else "采油树控制面板拔出"
        case("井口编号", task, create(task, label+well, wellhead_id=well))
    for i in range(60):
        cable = CABLE[i % 3]
        sep = ("", "为", "是", "：", "设置为")[(i//3) % 5]
        order = ["管缆类型"+sep+cable, f"水深{110+i}米"]
        case("管缆类型", PIPE, create(PIPE, "，".join(order if i%2 else order[::-1]),
                                  cable_type=cable, water_depth=110+i))
    for i in range(80):
        depth = 301+i
        window = "开始时间2026-12-18T08:23:00，结束时间2026-12-18T11:23:00"
        if i % 2:
            cable = CABLE[i % 3]
            q = (f"{window}，管缆类型{cable}，起点(17.60,111.00)，终点(17.70,111.10)，"
                 f"具体机器人编号OBSROV-75-001，携带工具为多波束声呐系统，水深{depth}米")
            case("多参数长句", PIPE, create(PIPE, q, water_depth=depth, cable_type=cable))
        else:
            well = f"B{i+1:02}"
            q = (f"{window}，水深{depth/1000:.3f}千米，油田名称陵水17-2，油田经纬度(17.52,110.15)，"
                 f"井口编号{well}，设备型号为通用工作级深海机器人 250HP，具体机器人编号为WROV-250-001，"
                 "携带工具为液压飞线插拔工具，优先级 7")
            case("多参数长句", TREE, create(TREE, q, water_depth=depth, wellhead_id=well))
    for i in range(40):
        n = 201+i
        if i % 2:
            well = f"C{i:02}"
            case("多轮修改", TREE, create(TREE, f"井口编号B07，水深{n}米", water_depth=n, wellhead_id="B07"),
                 step("井口编号改为"+well, water_depth=n, wellhead_id=well))
        else:
            cable = CABLE[i % 3]
            case("多轮修改", PIPE, create(PIPE, f"水深{n}米，管缆类型{cable}", water_depth=n, cable_type=cable),
                 step(f"把水深改为{(n+100)/1000:.3f}千米", water_depth=n+100, cable_type=cable))
    for i in range(20):
        n = 401+i
        case("等值重填", PIPE, create(PIPE, f"水深{n}米", water_depth=n),
             step(f"作业水深{n/1000:.3f}公里", water_depth=n))
    for i in range(20):
        n = 151+i
        q = ("水深300米，先别改", "不要把水深改为500米", "水深300米还是400米？", "如果水深是500米会怎么样？")[i%4]
        case("禁止误写", PIPE, create(PIPE, f"水深{n}米", water_depth=n), step(q, water_depth=n))
    for i in range(40):
        n = 201+i
        fault = ("omit", "depth_string", "depth_number", "duplicate", "well", "cable", "noise", "extra")[i%8]
        if fault in ("well", "omit"):
            well = f"D{i:02}"
            fields = dict(water_depth=n)
            if fault == "omit":
                fields["wellhead_id"] = well
            case("模型故障注入", TREE, create(TREE, f"井口编号{well}，水深{n}米", fault=fault,
                                        review=["wellhead_id"] if fault == "well" else [], **fields))
        elif fault in ("cable", "noise"):
            case("模型故障注入", PIPE, create(PIPE, f"管缆类型海底油气管道，水深{n}米", fault=fault,
                      review=["cable_type"] if fault == "cable" else [], water_depth=n,
                      **({"cable_type": CABLE[0]} if fault == "noise" else {})))
        elif fault == "extra":
            case("模型故障注入", PIPE, create(PIPE, f"水深{n}米", fault=fault, water_depth=n))
        else:
            case("模型故障注入", PIPE, create(PIPE, f"水深{n}米", water_depth=n),
                 step("把水深改为1.2千米", fault=fault, water_depth=n, review=["water_depth"]),
                 step("水深改为1200米", water_depth=1200))
    return samples


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in generate()), encoding="utf-8")
