"""Frozen expectations for edits to drafts with and without a selected unit."""
import json

TASKS = ("采油树控制面板插入", "采油树控制面板拔出")
WORK = "WROV-250-001"
ZERO = "请立即下达采油树插入面板任务，优先级为０！"
LEVELS = ("equipment_class", "equipment_family", "equipment_type", "equipment_unit_id")


def generate():
    rows = []

    def add(group, task, text, *, history=None, suffix="", depth=300, urgent=False,
            chosen=False, fault="", hold=False, start=300):
        rows.append(dict(id=f"UA{len(rows)+1:03}", category=group,
                         setup=f"创建{task}，水深{start}米" + suffix, text=text,
                         historical=history, fault=fault, unchanged=hold, start=start,
                         initial_unit=WORK if WORK in suffix else None,
                         expected=dict(task_type=task, water_depth=depth,
                                       equipment_unit_id=WORK if chosen else None,
                                       equipment_name="通用工作级深海机器人250HP-001" if chosen else None),
                         mode="emergency" if urgent else "normal"))

    for task in TASKS:
        title = "采油树" + task[-2:] + "面板任务"
        for lead, key in (("请立即下达", "为"), ("马上下达", " "), ("请立刻发布", "："), ("立即发布", "设为")):
            for zero in ("０", "0", "零"):
                add("优先级零", task, f"{lead}{title}，优先级{key}{zero}！", history=0, urgent=True)
    for task in TASKS:
        for level in range(4):
            add("旧草稿独立修改", task, "把当前任务设为紧急", history=level, urgent=True)
            add("旧草稿独立修改", task, f"把水深改为{320+level}米", history=level, depth=320+level)
            add("旧草稿独立修改", task, f"把当前任务设为紧急，水深改成{330+level}米。",
                history=level, depth=330+level, urgent=True)
    for task in TASKS:
        for suffix in ("", "，机号待定", "，具体机器人编号暂不指定", "，先别自动选择机器人"):
            add("新建与暂缓", task, "把当前草稿改成紧急模式", suffix=suffix, urgent=True)
            add("新建与暂缓", task, "水深改为350米", suffix=suffix, depth=350)
    for task in TASKS:
        for n in range(4):
            add("已有机号", task, "把当前任务设为紧急", suffix="，机号"+WORK,
                chosen=True, urgent=True, start=300+n, depth=300+n)
            add("已有机号", task, f"把水深改为{360+n}米", suffix="，机号"+WORK, chosen=True, depth=360+n)
    for task in TASKS:
        for level in range(4):
            add("选机授权", task, "指定机器人编号 "+WORK, history=level, chosen=True)
            add("选机授权", task, "请自动选择一台合适的机器人", history=level, chosen=True)
    for task in TASKS:
        for n, fault in enumerate(("wrong-id", "wrong-model", "wrong-family", "duplicate",
                                   "unknown", "mixed", "spurious-name", "drop")):
            add("模型候选故障", task, f"水深改为{370+n}米", history=n%4, depth=370+n, fault=fault)
    for task in TASKS:
        for n, text in enumerate(("这单是紧急的吗？", "这项任务的优先级为０吗？", "请推荐一台合适的机器人",
                                  "如果使用WROV-250-001，可以吗？", "设备编号WROV-250-001，先别改",
                                  "不要换成WROV-250-001", "机号WROV-250-999", "指定LROV-150-001")):
            add("查询及拒绝", task, text, history=n%4, hold=True)
    for task in TASKS:
        for n in range(4):
            add("后续明确选机", task, "使用通用工作级一号机", suffix="，机号待定", chosen=True,
                start=310+n, depth=310+n)
            add("后续明确选机", task, "你帮我选一台", suffix="，机号待定", chosen=True,
                start=310+n, depth=310+n)
    assert len(rows) == 144 and rows[0]["text"] == ZERO
    assert len({(r["setup"], r["historical"], r["text"]) for r in rows}) == len(rows)
    return rows


def restore_history(dm, case):
    """Remove the newer pending marker and retain zero to three catalog ancestors."""
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    version = dm.slot_store.version
    for key in (*LEVELS[case["historical"]:], "equipment_name"):
        snapshot["slot_store"]["slots"].pop(key, None)
        snapshot["task_state"].pop(key, None)
    dm.load_snapshot(snapshot, resume_draft=True)
    assert dm.slot_store.version == version
    assert sum(bool(dm.task_state.get(k)) for k in LEVELS) == case["historical"]
    assert not dm.task_state.get("equipment_name")
    assert dm.task_state["water_depth"] == case["start"]


def check_state(case, state, mode, setup=False):
    expected = case["expected"]
    if setup:
        expected = dict(expected, water_depth=case["start"], equipment_unit_id=case["initial_unit"],
                        equipment_name=expected["equipment_name"] if case["initial_unit"] else None)
    assert mode == ("normal" if setup else case["mode"]), mode
    for key, value in expected.items():
        assert state.get(key) == value, (key, state.get(key), value)
    assert not state.get("payload")
