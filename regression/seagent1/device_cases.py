"""Frozen, model-independent expectations for device and linked payload selection."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
INSPECT, BURY = "管缆巡检", "管缆埋设"
SONAR, TSS = "多波束声呐系统", "TSS管缆跟踪系统"
FLEET = (
    (INSPECT, "OBSROV-75-001", "观察级深海机器人 75HP", SONAR),
    (BURY, "CRAWLER-1600-001", "履带式海底重载作业机器人 1600HP", TSS),
    (INSPECT, "LROV-150-001", "轻型工作级深海机器人 150HP", SONAR),
    (INSPECT, "LROV-150-002", "轻型工作级深海机器人 150HP", SONAR),
    (BURY, "SPECIAL-600-001", "特种工作级深海机器人 600HP", TSS),
    (INSPECT, "AUV-324cc-001", "水下无人自主航行器 324CC", "侧扫声呐系统"),
    ("采油树控制面板插入", "WROV-250-001", "通用工作级深海机器人 250HP", "液压飞线插拔工具"),
    ("采油树控制面板拔出", "WROV-250-001", "通用工作级深海机器人 250HP", "液压飞线插拔工具"),
)
VERBS = ("我想做", "请创建", "安排", "计划开展", "帮我做")
ROUTES = ("read", "clarify", "partial", "reported")
FIELDS = ("drop", "wrong-id", "wrong-model", "wrong-family", "duplicate", "unknown",
          "mixed", "spurious-name")


def generate():
    cases = []

    def add(category, text, index, depth, *, setup="", kind="write", fault="", tool=True):
        task, unit, variant, payload = FLEET[index]
        expected = dict(task_type=task, equipment_type=variant, equipment_unit_id=unit, water_depth=depth)
        if tool:
            expected["payload"] = [payload]
        if kind == "model":
            expected["equipment_unit_id"] = None
        if kind == "unknown":
            expected = dict(task_type=task, equipment_unit_id=None)
        cases.append(dict(id=f"E{len(cases)+1:03}", category=category, setup=setup, text=text,
                          expected=expected, kind=kind, fault=fault))

    for n in range(40):
        task, unit, variant, tool = FLEET[n % 2]
        depth = 300 + n // 2
        points = "起始点(17.60,111.00)，结束点(17.70,111.10)"
        location = "管缆位置在(17.60,111.00)，" if n % 2 == 0 else f"水深{depth}米，"
        suffix = f"，水深{depth}米" if n % 2 == 0 else ""
        add(("TS-04", "TS-24")[n % 2],
            f"{VERBS[n//8]}{task}，开始时间{{start}}，结束时间{{end}}，{location}管缆类型为海底油气管道，"
            f"{points}{suffix}，设备型号为{variant}，具体机器人编号为{unit}，携带工具为{tool}，优先级 7",
            n % 2, depth, kind="complete")

    for n in range(80):
        task, unit, variant, tool = FLEET[n % 8]
        label = ("具体机器人编号为", "设备编号：", "机号 ", "机器人编号")[n//8 % 4]
        shown = unit.lower() if n//8 % 2 else unit
        model = f"设备型号为{variant}，" if n//8 % 3 else ""
        depth = 110 + n
        parts = [model + label + shown, f"携带工具为{tool}", f"水深{depth}米"]
        if n % 3 == 1:
            parts.reverse()
        add("目录机号", VERBS[n//8 % 5]+task+"，"+("，", "；", "\n")[n % 3].join(parts), n % 8, depth)

    for n in range(20):
        add("一型多机", f"{VERBS[n%5]}管缆巡检，水深{210+n}米，设备型号为{FLEET[2][2]}。",
            2, 210+n, kind="model", tool=False)

    for n in range(100):
        depth = 230+n
        setup = f"创建管缆巡检，水深{depth}米，机器人编号LROV-150-001，携带工具为多波束声呐系统。"
        if n < 20:
            add("草稿换机", ("机器人换成 ", "改用设备编号", "指定机器人编号", "机号改成")[n%4]+"LROV-150-002", 3, depth, setup=setup)
        elif n < 60:
            conflict = ("机器人编号OBSROV-75-001，设备型号为轻型工作级深海机器人 150HP",
                        "机器人编号OBSROV-75-001，同时指定LROV-150-002",
                        "设备编号CRAWLER-1600-001", "机器人编号OBSROV-75-001，携带工具为五自由度机械臂",
                        "机号OBSROV-75-999")[n%5]
            add("冲突回滚", conflict + "，水深改为200米", 2, depth, setup=setup, kind="hold")
        elif n < 80:
            add("未知编号", f"请创建管缆巡检，设备编号 OBSROV-75-{800+n}，不要自动换成其他机器", 0, None,
                kind="unknown", tool=False)
        else:
            text = ("只查机器人编号OBSROV-75-001的状态", "如果用OBSROV-75-001，能否作业？",
                    "机器人编号LROV-150-002，先别改", "设备编号OBSROV-75-001，等我确认再改")[n%4]
            add("查询或暂缓", text, 2, depth, setup=setup, kind="hold")

    for n, fault in enumerate(ROUTES + FIELDS):
        for j in range(10):
            idx = j % 2
            task, unit, variant, tool = FLEET[idx]
            depth = 120+n*10+j
            add("意图注入" if fault in ROUTES else "抽取注入",
                f"{VERBS[j//2]}{task}，设备型号为{variant}，具体机器人编号为{unit}，"
                f"作业水深{depth}米，携带工具为{tool}。", idx, depth, fault=fault)
    assert len(cases) == len({(c['setup'], c['text']) for c in cases}) == 360
    return cases


if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(c, ensure_ascii=False)+"\n" for c in generate()), encoding="utf-8")
