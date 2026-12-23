"""Frozen, registry-independent expectations for typed device identity."""
import json

from regression.seagent1.device_cases import FLEET

LIGHT = FLEET[2][2]
BASE = "创建管缆巡检，水深300米"
# Family ID, variant ID, family alias and physical display name.
NAMES = {
    2: ("light_work_class_rov", "light_work_class_rov_150hp", "天鹰座", "轻型工作级深海机器人150HP-001"),
    3: ("light_work_class_rov", "light_work_class_rov_150hp", "轻型ROV", "轻型工作级深海机器人150HP-002"),
    0: ("observation_rov", "observation_rov_75hp", "观察级", "观察级深海机器人75HP-001"),
    1: ("crawler_heavy_seabed_robot", "crawler_heavy_seabed_robot_1600hp", "金牛座", "履带式海底重载作业机器人1600HP-001"),
    4: ("special_work_class_robot", "special_work_class_robot_600hp", "凤凰座", "特种工作级深海机器人600HP-001"),
}


def generate():
    rows = []

    def add(group, text, *, setup="", index=2, depth=300, unit=False, historical=None,
            payload=None, fault="", unchanged=False, hint=""):
        task, code, model, _ = FLEET[index]
        expected = dict(task_type=task, water_depth=depth, equipment_type=model,
                        equipment_unit_id=code if unit else None,
                        equipment_name=NAMES[index][3] if unit else None, payload=payload or [])
        rows.append(dict(id=f"DI{len(rows)+1:03}", category=group, setup=setup, text=text,
                         expected=expected, historical=historical, fault=fault, unchanged=unchanged, hint=hint))

    for family in ("轻型机器人", "轻型工作级", "天鹰座", "轻型巡检机器人", "轻型深海机器人"):
        for term in (f"使用150马力{family}", f"请用150马力的{family}", f"换成{family}150马力",
                     f"采用{family}的150马力", f"选用150匹{family}", f"指定{family}150匹",
                     f"请使用150 匹的{family}", f"设备型号为{family} 150 马力"):
            add("中文口语和别名", term, setup=BASE)
    for family in ("轻型机器人", "轻型ROV", "Tianying", "天鹰座", "轻型工作级深海机器人"):
        for term in (f"使用150HP {family}", f"选用{family}150hp", f"请用150 Hp的{family}", f"指定{family} 150 HP"):
            add("英文规格排列", BASE + "，" + term)

    for group, count in (("旧版设备恢复", 6), ("编号和显示名等价", 4)):
        for index, (family, model, alias, display) in NAMES.items():
            task, code, full, tool = FLEET[index]
            if index in (2, 3):
                tool = "激光标尺"
            setup = f"创建{task}，机器人编号{code}，携带工具为{tool}"
            legacy = [
                dict(equipment_family=family), dict(equipment_type=model), dict(equipment_family=alias),
                dict(equipment_family=family, equipment_type=model), dict(equipment_unit_id=display),
                dict(equipment_family=alias, equipment_type=model, equipment_unit_id=display),
            ]
            equivalent = [
                dict(equipment_family=family, equipment_unit_id=display),
                dict(equipment_type=model, equipment_unit_id=display),
                dict(equipment_family=alias, equipment_unit_id=code),
                dict(equipment_family=family, equipment_type=full, equipment_unit_id=code),
            ]
            for n, fixture in enumerate(legacy if count == 6 else equivalent):
                depth = (500 if count == 6 else 410) + n
                add(group, f"水深{depth}米", setup=setup, index=index, unit=True, depth=depth,
                    payload=[tool], historical=fixture)

    for text, hint in [
        ("使用150马力轻型机器人，机号OBSROV-75-001", "不一致"),
        ("使用150匹轻型机器人，改用75马力观察级机器人", "不一致"),
        ("使用天鹰座一号机，改用天鹰座二号机", "冲突"),
        ("指定LROV-150-001，机号LROV-150-002", "冲突"),
        ("使用600马力特种工作级机器人", "不匹配"), ("使用1600匹履带式机器人", "不匹配"),
        ("选用600HP凤凰座", "不匹配"), ("改用金牛座1600HP", "不匹配"),
        ("设备型号为150马力观察级机器人", "无法确认"), ("设备型号为轻型机器人155HP", "无法确认"),
        ("设备型号为轻型150HP75HP", "无法确认"), ("设备型号为150CC轻型机器人", "无法确认"),
        ("不要换成150马力轻型机器人", ""), ("请查询150马力轻型机器人的状态", ""),
        ("使用150马力轻型机器人，先别改", ""), ("150马力轻型机器人还是75马力观察级机器人？", ""),
        ("如果用150马力轻型机器人，可以吗？", ""), ("请介绍150匹轻型机器人", ""),
        ("举例：使用150马力轻型机器人", ""), ("选用150马力轻型机器人，等我确认再改", ""),
    ]:
        add("歧义及不兼容", text, setup=BASE + "，机号OBSROV-75-001",
            index=0, unit=True, unchanged=True, hint=hint)
    for n, fault in enumerate(("wrong-id", "mixed", "duplicate", "unknown", "spurious-name", "wrong-model", "wrong-family")):
        add("错误模型候选", f"创建管缆巡检，水深{230+n}米，使用150马力轻型机器人",
            depth=230+n, fault=fault if n < 5 else "wrong-id")
        add("错误模型候选", f"创建管缆巡检，水深{250+n}米，使用观察级一号机",
            index=0, unit=True, depth=250+n, fault=fault)
    assert len(rows) == 144
    return rows


def restore_history(dm, case):
    """Exercise the actual snapshot loader before an unrelated edit."""
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    version = dm.slot_store.version
    for key, value in case["historical"].items():
        slot = snapshot["slot_store"]["slots"][key]
        assert slot["status"] == "valid"
        slot.update(value=value, raw_value=value)
        snapshot["task_state"][key] = value
    dm.load_snapshot(snapshot, resume_draft=True)
    assert dm.slot_store.version == version
    check_state(case, dm.task_state, before_edit=True)


def check_state(case, state, *, before_edit=False):
    for key, expected in case["expected"].items():
        if before_edit and key == "water_depth":
            assert state.get(key) is None
            continue
        actual = state.get(key)
        if key == "equipment_type" and case["historical"]:
            assert actual in (expected, case["historical"].get(key, expected)), (key, actual, expected)
        else:
            assert (actual or [] if key == "payload" else actual) == expected, (key, actual, expected)
