"""Frozen expectations for the same 72 scripted and browser journeys."""
from regression.seagent1.device_cases import FLEET

OBS, FIRST, SECOND, WORK = (FLEET[i][1] for i in (0, 2, 3, 6))
LIGHT = FLEET[2][2]
CREATE = "创建管缆巡检，水深300米"
EXISTING = CREATE + "，机器人编号" + FIRST
WAIT = "创建采油树控制面板插入，水深300米，机号待定"
OPTIONS = "请推荐一台合适的机器人"


def generate():
    rows = []

    def add(group, text, unit=None, *, setup=(), fault="", depth=300, model=None,
            task="管缆巡检", unchanged=False, mentions=(), tool=None):
        if unit:
            model = next(v for _, u, v, _ in FLEET if u == unit)
        rows.append(dict(id=f"DA{len(rows)+1:03}", category=group, setup=list(setup),
                         text=text, fault=fault, unchanged=unchanged, mentions=list(mentions),
                         expected=dict(task_type=task, equipment_unit_id=unit,
                                       equipment_type=model, water_depth=depth, payload=[tool] if tool else [])))

    # 20 explicit choices, including physical aliases and replacements.
    aliases = ("观察级一号机", "金牛座001", "天鹰座一号机", "轻型二号机",
               "特种型001", "AUV一号机", "通用工作级一号机", "奇点001")
    for i, (task, unit, _, tool) in enumerate(FLEET):
        add("明确机号", f"创建{task}，机器人编号{unit.lower()}，水深300米，携带工具为{tool}",
            unit, task=task, tool=tool, fault=("", "wrong-id", "mixed", "drop")[i % 4])
        add("设备别名", f"创建{task}，使用{aliases[i]}，水深300米", unit, task=task,
            fault=("wrong-id", "drop", "", "wrong-model")[i % 4])
    for text, unit, fault in [
        ("机器人换成LROV-150-002", SECOND, "drop"), ("改用设备编号OBSROV-75-001", OBS, "wrong-id"),
        ("改用天鹰座二号机", SECOND, "mixed"), ("指定机器人编号 AUV-324CC-001", FLEET[5][1], ""),
    ]:
        add("明确换机", text, unit, setup=[EXISTING], fault=fault)

    # 20 unrequested proposals, unrelated edits, references and negations.
    for i, fault in enumerate(("wrong-id", "wrong-model", "wrong-family", "spurious-name",
                               "mixed", "forged", "class", "description")):
        add("未提设备", f"创建管缆巡检，水深{240+i}米", fault=fault, depth=240+i)
    for i, fault in enumerate(("wrong-id", "wrong-family", "mixed", "spurious-name", "forged", "wrong-model")):
        add("只改水深", f"把水深改为{310+i}米", FIRST, setup=[EXISTING], depth=310+i, fault=fault)
    for text in ("不要换成OBSROV-75-001", "请查询设备编号OBSROV-75-001的状态",
                 "如果使用OBSROV-75-001，能执行吗？", "机器人编号OBSROV-75-001，先别改",
                 "别用天鹰座二号机", "上次的记录：机器人编号OBSROV-75-001"):
        add("非选择引用", text, FIRST, setup=[EXISTING], unchanged=True)

    # 16 catalog decisions. Parent choices never resolve a multi-unit variant.
    for term in ("设备型号为" + LIGHT, "选用轻型ROV 150HP", "选择150HP", "使用天鹰座150HP",
                 "使用轻型工作级机器人", "先用天鹰座", "选用轻型工作级ROV", "机器人先定轻型工作级"):
        add("型号与系列", CREATE + "，" + term, model=LIGHT, fault="wrong-id")
    for text, hint in (
        ("机器人编号OBSROV-75-001，设备型号为" + LIGHT, "不一致"),
        ("使用天鹰座二号机，设备型号为观察级深海机器人 75HP", "不一致"),
        ("机号OBSROV-75-001，同时指定LROV-150-002", "冲突"),
        ("使用天鹰座一号机，改用天鹰座二号机", "冲突"),
        ("机器人编号OBSROV-75-999", "未登记"), ("使用CRAWLER-1600-001", "不匹配"),
        ("机器人编号OBSROV-75-001，机器人系列为轻型工作级", "不一致"),
        ("设备型号为观察级深海机器人 777HP", "无法确认"),
    ):
        add("真实冲突", text, FIRST, setup=[EXISTING], unchanged=True, mentions=[hint])

    # 16 deferral, recommendation, visible ordinals and delegated choice.
    for hold in ("机号待定", "机器人暂时不确定", "先别自动选择机器人", "具体机器人编号暂不指定"):
        add("暂缓", CREATE + "，" + hold, fault="wrong-id", mentions=["暂未选择"])
    for text in ("推荐一台机器人", "请推荐一个合适的设备"):
        add("只推荐", text, setup=[CREATE], unchanged=True, mentions=["确认", OBS])
    for text in ("你帮我选一台", "请自动选择一台合适的机器人"):
        add("授权但不唯一", text, setup=[CREATE], unchanged=True, mentions=["无法唯一"])
        add("唯一授权", text, WORK, setup=[WAIT], task=FLEET[6][0], mentions=["自动"])
    add("确认单一推荐", "就用你刚才推荐的那台", WORK, setup=[WAIT, OPTIONS], task=FLEET[6][0])
    add("拒绝模糊确认", "就用你刚才推荐的那台", setup=[CREATE, OPTIONS], unchanged=True, mentions=["明确"])
    light_setup = CREATE + "，使用天鹰座，机号待定"
    for text, unit in (("选第二台", SECOND), ("就用第一台", FIRST)):
        add("按可见序号", text, unit, setup=[light_setup, OPTIONS], mentions=[unit])
    add("过期序号", "选第二台", setup=[light_setup, OPTIONS, "水深改为350米"],
        depth=350, model=LIGHT, unchanged=True)
    add("越界序号", "选第三台", setup=[light_setup, OPTIONS], model=LIGHT, unchanged=True, mentions=["明确"])
    assert len(rows) == len({(*r["setup"], r["text"]) for r in rows}) == 72
    return rows
