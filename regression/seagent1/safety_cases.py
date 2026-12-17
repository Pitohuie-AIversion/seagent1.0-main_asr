"""Versioned, deterministic samples. No model-generated labels or live side effects."""
from datetime import timedelta
import json
from pathlib import Path


TASKS = (
    ("管缆巡检", "OBSROV-75-001", "多波束声呐系统"),
    ("管缆巡检", "AUV-324cc-001", "侧扫声呐系统"),
    ("采油树控制面板插入", "WROV-250-001", "液压飞线插拔工具"),
    ("采油树控制面板拔出", "WROV-250-001", "液压飞线插拔工具"),
    ("管缆埋设", "SPECIAL-600-001", "TSS管缆跟踪系统"),
)

CONDITIONS = (
    ("边界正常", "water_current_velocity", 0.5, None),
    ("中流速", "water_current_velocity", 0.8, "C015"),
    ("高流速", "water_current_velocity", 1.2, "C016"),
    ("超流速", "water_current_velocity", 1.21, "C017"),
    ("离线", "overall_status", "offline", "C020"),
    ("占用", "overall_status", "busy", "C020"),
    ("障碍密集", "obstacle_density", "high", "C011"),
    ("母船支援弱", "mothership_support", "weak", "C012"),
    ("中浑浊", "water_turbidity", 10, "C013"),
    ("高浑浊", "water_turbidity", 10.1, "C014"),
    ("低置信度", "confidence", 0.49, "C018"),
    ("生存系统异常", "survival_status", "abnormal", "C021"),
    ("推进器异常", "thruster_status", "abnormal", "C022"),
    ("定深异常", "depth_keeping_status", "abnormal", "C023"),
    ("声呐异常", "sonar_status", "abnormal", "C024"),
    ("视觉异常", "vision_status", "abnormal", "C025"),
    ("末端异常", "end_effector_status", "abnormal", "C026"),
    ("通信异常", "tether_connection_status", "abnormal", "C027"),
    ("计划到期遇强流", "water_current_velocity", 1.4, "C032"),
    ("确认前流速突变", "water_current_velocity", 1.5, "C017"),
)
FLOWS = ("多轮补齐", "刷新恢复", "旧页提交", "回包丢失", "历史恢复")


EXTRA = ("管缆巡检", "LROV-150-002", "多波束声呐系统")


def generate():
    for k, (name, unit, tool) in enumerate(TASKS):
        for i, (label, key, value, rule) in enumerate(CONDITIONS):
            if rule == "C027" and unit.startswith("AUV"):
                key = "acoustic_comms_status"
            if rule == "C032" and name.endswith("拔出"):
                label = "计划到期拔出协议拒绝"
            yield dict(id=f"S{k*20+i+1:03}", category=label, name=name, unit=unit, tool=tool,
                       depth=240+k*21+i, telemetry={key: value}, rule=rule, holdout=(k+i)%5 == 4)
        for i in range(20):
            yield dict(id=f"X{k*20+i+1:03}", category=FLOWS[i%5], name=name, unit=unit, tool=tool,
                       depth=340+k*21+i, telemetry={}, rule=None, holdout=(k+i//5+i)%5 == 4)

    # Independent, previously unused unit. Keep this group out of pilot runs.
    name, unit, tool = EXTRA
    for i, condition in enumerate((0, 1, 2, 3, 4, 5, 9, 12, 18, 19)):
        label, key, value, rule = CONDITIONS[condition]
        yield dict(id=f"S{101+i}", category=label, name=name, unit=unit, tool=tool,
                   depth=280+i, telemetry={key: value}, rule=rule, holdout=True)
        yield dict(id=f"X{101+i}", category=FLOWS[i%5], name=name, unit=unit, tool=tool,
                   depth=320+i, telemetry={}, rule=None, holdout=True)


def message(case, now):
    start = now.replace(microsecond=0, tzinfo=None) + timedelta(minutes=125 if case["rule"] == "C032" else 5)
    end = start + timedelta(hours=3)
    location = ("油田陵水17-2气田，油田经纬度(17.52,110.15)，井口编号B07" if "采油树" in case["name"]
                else "管缆类型海底油气管道，起点(17.60,111.00)，终点(17.70,111.10)")
    line = (f"帮我创建{case['name']}任务，开始时间{start.isoformat()}，结束时间{end.isoformat()}，"
            f"{location}，具体机器人编号{case['unit']}，携带工具为{case['tool']}。")
    if case["category"] != "多轮补齐":
        line = line[:-1] + f"，水深{case['depth']}米。"
    return line


DATA = Path(__file__).with_name("safety_cases.jsonl")
if __name__ == "__main__":
    DATA.write_text("".join(json.dumps(c, ensure_ascii=False)+"\n" for c in generate()), encoding="utf-8")
