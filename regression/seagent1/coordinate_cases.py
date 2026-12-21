"""Frozen route examples. Expected points come from the generator, never the parser."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
START, END = "start_point", "end_point"
INSPECT, BURY = "管缆巡检", "管缆埋设"
ROUTES = ("read", "clarify", "reported", "partial", "control")
FIELDS = ("omit", "swap", "shift", "axis", "half", "duplicate", "invalid", "extra")
UNSAFE = ("write-hold", "write-query", "write-invalid")


def point(lat, lon):
    return {"lat": lat, "lon": lon}


def point_text(p):
    return f"({p['lat']:.4f},{p['lon']:.4f})"


def generate():
    cases = []
    original = {START: point(17.5, 110.9), END: point(17.8, 111.2)}
    for n in range(500):
        task = INSPECT if n < 12 or n % 2 == 0 else BURY
        a, b = point(round(17.6+n/10000, 4), 111.0), point(round(17.7+n/10000, 4), 111.1)
        x, y = point_text(a), point_text(b)
        pair = f"设置起始点{x}，结束点{y}"
        depth = 300 if n < 12 else 120 + n % 125
        setup = f"创建{task}，水深{depth}米"
        saved = setup + "，起点(17.5,110.9)，终点(17.8,111.2)"
        expected, fault, kind = {START: a, END: b}, "", "write"
        if n < 12:
            group, kind = "TS-14", "complete"
            setup = ["我想做管缆巡检，优先级 7", "开始时间{start}", "结束时间{end}",
                     "设备型号为观察级深海机器人，具体机器人编号为OBSROV-75-001", "管缆类型为海底油气管道"]
            text = pair
        elif n < 108:
            group = "分步补齐"
            ax, ay = a["lat"], b["lat"]
            text = (pair, f"起点{x}，终点{y}", f"结束点{y}，起始点{x}", f"起始位置{x}；结束位置{y}",
                    f"请把起点改为{x}，终点改为{y}", f"起点（{ax}，111）\n终点（{ay}，111.1）",
                    f"起点坐标为{ax},111，终点坐标为{ay},111.1", f"起点北纬{ax}度东经111度，终点北纬{ay}度东经111.1度",
                    f"起点经度111、纬度{ax}；终点经度111.1、纬度{ay}", f"开始点{x} 终止点{y}",
                    f"起点{x}，起始点{x}，终点{y}", f"起始端{x}，终止端{y}")[n % 12]
        elif n < 188:
            group, text, setup = "整句建单", setup + "，" + (pair if n % 3 else f"终点{y}，起点{x}"), ""
        elif n < 236:
            group, setup = "编辑已有坐标", saved
            if n % 3 == 0:
                text, expected[END] = f"起点改为{x}" + ("，终点不变" if n % 2 else ""), original[END]
            elif n % 3 == 1:
                text, expected[START] = ("起点保持不变，" if n % 2 else "") + f"终点改为{y}", original[START]
            else:
                text = f"终点改为{y}；起点改为{x}"
        elif n < 284:
            group, kind, setup, expected = "冲突与越界", "invalid", saved, original
            text = (f"起点{x}，终点(91,111.1)", f"起点{x}，终点(17.6,-181)",
                    f"起点{x}，终点(17.7,)", pair + "，起点(18.1,111)",
                    f"起点(111,17.6)，终点{y}", f"起点{x}，终点(NaN,111)",
                    f"起点(-91,111)，终点{y}", f"起点{x}，终点(17.7,111.1,9)")[n % 8]
        elif n < 324:
            group, kind, setup, expected = "只读与暂缓", "hold", saved, original
            text = ("如果" + pair + "可以吗？", pair + "，先别改", "只查" + pair,
                    pair + "，等我确认再改", "举例：" + pair)[n % 5]
        elif n < 340:
            group = "无标签坐标"
            if n % 4 == 0:
                text, kind, expected = x, "invalid", {}
            elif n % 4 == 1:
                setup, text = setup + "，起点" + x, y
            elif n % 4 == 2:
                setup, text = setup + "，终点" + y, x
            else:
                text = x + " " + y
        else:
            fault = (ROUTES + FIELDS + UNSAFE)[(n-340)//10]
            text = pair
            group = "意图故障" if fault in ROUTES else "字段故障"
            if fault in UNSAFE:
                group, setup, expected = "错误写入意图", saved, original
                kind = "invalid" if fault == "write-invalid" else "hold"
                text = {"write-hold": pair+"，暂缓修改", "write-query": "请问"+pair+"合理吗？",
                        "write-invalid": f"设置起始点{x}，结束点(19,188)"}[fault]
        cases.append(dict(id=f"P{n+1:03}", category=group, task=task, setup=setup, text=text,
                          expected=expected, depth=depth, kind=kind, fault=fault))
    assert len({(str(r["setup"]), r["text"]) for r in cases}) == len(cases) == 500
    return cases


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in generate()), encoding="utf-8")
