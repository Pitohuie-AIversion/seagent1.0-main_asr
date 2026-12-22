"""Frozen conversation and retry expectations shared by pytest and browser runs."""
from regression.seagent1.device_cases import FLEET, INSPECT, SONAR

OBS, FIRST, SECOND = (FLEET[i][1] for i in (0, 2, 3))
ARM = "五自由度机械臂"
CREATE = "创建管缆巡检，水深300米"
DRAFT = CREATE + "，机器人编号" + FIRST
LOADED = DRAFT + "，携带工具为" + SONAR
WITH_ARM = DRAFT + "，携带工具为" + ARM


def generate():
    rows = []

    def add(text, unit, tool=None, *, setup=(), depth=300, task=INSPECT, fault="", hold="", model=None):
        if unit:
            model = next(v for _, u, v, _ in FLEET if u == unit)
        group = "设备工具联动" if len(rows) < 16 else "草稿恢复与换机" if len(rows) < 28 else "异常回滚与重试"
        rows.append(dict(id=f"DC{len(rows)+1:03}", category=group, setup=list(setup), text=text,
                         fault=fault, unchanged=bool(hold), mentions=[hold] if hold else [],
                         expected=dict(task_type=task, equipment_type=model, equipment_unit_id=unit,
                                       water_depth=depth, payload=[tool] if tool else [])))

    for i, (task, unit, _, tool) in enumerate(FLEET):
        add(f"创建{task}，水深{280+i}米，机器人编号{unit}，携带工具为{tool}",
            unit, tool, depth=280+i, task=task)
    add("机器人换成" + SECOND, SECOND, SONAR, setup=[LOADED])
    add("改用设备编号" + OBS, OBS, SONAR, setup=[LOADED])
    add("改用设备编号" + OBS, FIRST, ARM, setup=[WITH_ARM], hold="未修改")
    add("携带工具改为" + ARM, FIRST, ARM, setup=[LOADED])
    add("清空携带工具", FIRST, setup=[WITH_ARM])
    add("改用设备编号" + OBS, OBS, setup=[WITH_ARM, "清空携带工具"])
    add("携带工具为" + ARM, OBS, setup=[CREATE + "，使用观察级一号机"], hold="未修改")
    add("机器人换成" + OBS + "，携带工具改为" + SONAR, OBS, SONAR, setup=[WITH_ARM])

    add("改用天鹰座二号机", SECOND, setup=[DRAFT])
    add("改用观察级一号机", OBS, setup=[DRAFT])
    add("机器人编号" + FIRST, FIRST, setup=[CREATE + "，机号待定"])
    add("机器人编号" + SECOND, SECOND, setup=[CREATE + "，使用天鹰座，机号待定"])
    add("水深改为315米", FIRST, SONAR, setup=[LOADED], depth=315)
    add("把水深改为325米", None, setup=[CREATE + "，使用天鹰座，机号待定"],
        model=FLEET[2][2], depth=325)
    add("不要换成" + SECOND, FIRST, SONAR, setup=[LOADED], hold="未修改设备")
    add("机器人编号OBSROV-75-999", FIRST, SONAR, setup=[LOADED], hold="未登记")
    add("改用CRAWLER-1600-001", FIRST, SONAR, setup=[LOADED], hold="不匹配")
    add("机器人编号" + OBS + "，设备型号为" + FLEET[2][2], FIRST, SONAR, setup=[LOADED], hold="不一致")
    add("请选择机器人编号" + SECOND, SECOND, ARM, setup=[WITH_ARM, "改用设备编号" + OBS])
    add("机器人换成" + FIRST, FIRST, SONAR, setup=[LOADED, "改用设备编号" + OBS])

    for i, fault in enumerate(("wrong-unit", "lost-unit", "wrong-name", "wrong-model",
                               "wrong-family", "wrong-class", "invalid-unit", "missing-name")):
        add(f"机器人换成{SECOND}，水深改为{330+i}米", SECOND, depth=330+i, setup=[DRAFT], fault=fault)
    add("水深改为340米", FIRST, SONAR, depth=340, setup=[LOADED], fault="unrequested-unit")
    add("水深改为341米", FIRST, SONAR, depth=341, setup=[LOADED], fault="lost-tools")
    add("水深改为342米", FIRST, SONAR, depth=342, setup=[LOADED], fault="incompatible-tools")
    add("机器人换成" + SECOND + "，携带工具改为" + ARM, SECOND, ARM, setup=[LOADED], fault="mutated-list")
    assert len({(*c["setup"], c["text"]) for c in rows}) == len(rows) == 40
    return rows


def corrupt(slots, fault):
    if fault in ("wrong-unit", "unrequested-unit"):
        serial = FIRST if fault == "wrong-unit" else SECOND
        slots["equipment_unit_id"].value = serial
        slots["equipment_name"].value = "轻型工作级深海机器人150HP-" + serial[-3:]
    elif fault == "lost-unit":
        slots.pop("equipment_unit_id")
    elif fault == "invalid-unit":
        slots["equipment_unit_id"].status = "invalid"
    elif fault == "missing-name":
        slots.pop("equipment_name")
    elif fault == "lost-tools":
        slots.pop("payload")
    elif fault == "mutated-list":
        slots["payload"].value[:] = [SONAR]
    else:
        field, value = {
            "wrong-name": ("equipment_name", "QA_INTERNAL"),
            "wrong-model": ("equipment_type", "观察级深海机器人 75HP"),
            "wrong-family": ("equipment_family", "观察级深海机器人"),
            "wrong-class": ("equipment_class", "AUV"),
            "incompatible-tools": ("payload", ["高压水射流喷冲埋设模块"]),
        }[fault]
        slots[field].value = value
