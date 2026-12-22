"""Dialogue-level tool authorization cases with independent model faults and expected lists."""
OBS, LIGHT, CRAWLER = "OBSROV-75-001", "LROV-150-001", "CRAWLER-1600-001"
MULTI, SIDE, LASER = "多波束声呐系统", "侧扫声呐系统", "激光标尺"
ARM, CUT, TSS = "五自由度机械臂", "机械切割开沟模块", "TSS管缆跟踪系统"


def generate():
    cases = []

    def add(group, setup, text, fault, items, unit, depth, expected, *, prompt="", unchanged=False):
        cases.append(dict(id=f"PA{len(cases)+1:03}", group=group, setup=setup, text=text,
                          fault=fault, items=items, unit=unit, depth=depth, expected=expected,
                          prompt=prompt, unchanged=unchanged))

    for i in range(30):
        depth = 100 + i
        device = ["使用", "指定机器人", "机器人编号为", "设备编号", "机号"][i % 5]
        add("首次指定设备", f"创建管缆埋设，水深{depth}米", f"{device}{CRAWLER}",
            "candidate" if i < 15 else "add", [[TSS], [CUT], [CUT, TSS]][i % 3], CRAWLER, depth, [])

    for i in range(25):
        depth = 130 + i
        text = (f"使用{CRAWLER}，水深{depth}米，电缆，海洋石油681，开始时间2030-10-10T09:00:00，"
                "结束时间2030-10-10T17:00:00，起始点(20.8,115.7)，结束点(20.82,115.75)")
        add("多参数建单", "创建管缆埋设，油田为流花11-1油田", text,
            "candidate" if i % 2 == 0 else "add", [[TSS], [CUT], [CUT, TSS]][i % 3], CRAWLER, depth, [])

    base = f"创建管缆巡检，机器人编号{OBS}，水深300米"
    for i in range(45):
        depth = 200 + i
        fault = "candidate" if i < 20 else ("add", "remove", "replace", "clear")[i % 4]
        items = {"remove": [MULTI], "clear": []}.get(fault, [SIDE])
        add("清单覆盖" if i < 20 else "列表变更", base + f"，携带{MULTI}和{LASER}",
            f"使用{OBS}，水深改为{depth}米", fault, items, OBS, depth, [MULTI, LASER])

    for text, expected in [
        ("多波束声呐", [MULTI]), ("激光标尺", [LASER]), ("侧扫声呐系统", [SIDE]),
        ("选第一个", [MULTI]), ("第二个", [LASER]), ("选3", [SIDE]), ("选最后一个", [SIDE]),
        ("添加多波束声纳", [MULTI]), ("携带工具选激光标尺", [LASER]), ("配备侧扫声呐", [SIDE]),
        ("确认选择载荷：激光标尺、多波束声呐系统", [LASER, MULTI]),
        ("确认选择Payload：侧扫声呐系统", [SIDE]), ("负载为激光标尺和侧扫声呐", [LASER, SIDE]),
        ("携带工具为多波束声呐系统", [MULTI]), ("Carry multibeam sonar.", [MULTI]),
        ("带上多波束和激光标尺", [MULTI, LASER]), ("载荷设为侧扫声呐", [SIDE]),
        ("携带工具：侧扫声呐、激光标尺", [SIDE, LASER]), ("增加激光标尺", [LASER]),
        ("选择多波束声呐系统", [MULTI]),
    ]:
        add("明确选择", base, text, "candidate", [SIDE if SIDE not in expected else MULTI],
            OBS, 300, expected, prompt=f"请选携带工具：\n1. {MULTI}\n2. {LASER}\n3. {SIDE}")

    for i in range(15):
        depth = 240 + i
        old = ARM if i % 3 == 2 else MULTI
        setup = f"创建管缆巡检，机器人编号{LIGHT}，水深{depth}米，携带{old}"
        text = f"机器人换成{OBS}" + ("，再加激光标尺" if i % 3 == 1 else "")
        add("设备联动", setup, text, "candidate", [SIDE], LIGHT if old == ARM else OBS, depth,
            [MULTI, LASER] if i % 3 == 1 else [old], unchanged=old == ARM)

    for text in ("现在携带了哪些工具？", "工具我稍后再选", "不用加激光标尺", "请推荐工具",
                 "先别清空工具", "不要带侧扫声呐", "假如加装激光标尺可以吗？", "先不添加侧扫声呐",
                 "别加激光标尺", "清单保持不变", "现在有哪些工具？", "暂不携带侧扫声呐",
                 "不要删除多波束声呐", "如果加装侧扫声呐会怎么样？", "工具稍后再选"):
        add("只读或暂缓", base + f"，携带{MULTI}", text, "candidate", [SIDE], OBS, 300, [MULTI],
            unchanged=True)
    return cases
