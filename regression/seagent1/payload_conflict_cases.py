"""Synthetic pending edits. The old value and the proposal must remain distinguishable."""
import json

MULTI, SIDE, LASER = "多波束声呐系统", "侧扫声呐系统", "激光标尺"
UNIT = "LROV-150-002"


def generate():
    rows = []
    for n, (original, proposed) in enumerate((
        ([MULTI], [LASER]), ([LASER], [SIDE, MULTI]),
        ([SIDE, LASER], [MULTI]), ([MULTI, SIDE], [LASER, SIDE]),
    )):
        def add(group, text, action, *, candidate=proposed, fault="", multi=False, depth=300):
            expected = {"cancel": original, "accept": candidate, "clear": [], "set": [SIDE],
                        "keep": original, "edit": original}[action]
            rows.append(dict(id=f"PC{len(rows)+1:03}", category=group, action=action,
                             setup=f"创建管缆巡检，机器人编号{UNIT}，携带工具为{'、'.join(original)}，水深300米",
                             text=text, original=original, candidate=candidate, fault=fault,
                             multi=multi, depth=depth, expected=expected))

        for text in ("取消载荷修改", "请取消工具修改", "放弃携带工具的修改", "撤销本次工具修改",
                     "保留原携带工具", "取消这次载荷变更。"):
            add("取消并保留", text, "cancel")
        for text in ("确认载荷修改", "确认携带工具的修改", "请确认工具修改", "采用候选工具清单"):
            add("明确确认", text, "accept")
        for text in ("取消载荷修改了吗？", "先不确认工具修改", "不要取消载荷修改", "如果确认工具修改会怎样？",
                     "当前有哪些工具？"):
            add("查询和否定", text, "keep")
        for text, action in (("清空携带工具", "clear"), ("携带工具改为侧扫声呐系统", "set")):
            add("清空或替换", text, action)
        for depth in (310+n, 360+n):
            add("独立修改", f"水深改为{depth}米", "edit", depth=depth)
        for text, action in (("取消工具修改", "cancel"), ("确认载荷修改", "accept"), ("确认这个修改", "keep")):
            add("多个冲突", text, action, multi=True)
        for items in (["未登记工具QA"], ["液压飞线插拔工具"], [LASER, "未登记工具QA"]):
            add("不合法候选", "确认工具修改", "keep", candidate=items)
        for fault, action in (("read", "cancel"), ("clarify", "cancel"), ("wrong-id", "accept"),
                              ("wrong-model", "cancel"), ("mixed", "accept")):
            add("模型故障", "取消载荷修改" if action == "cancel" else "确认工具修改", action, fault=fault)
    assert len(rows) == 120
    return rows


def restore_conflict(dm, case):
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    store = snapshot["slot_store"]
    slot = store["slots"]["payload"]
    assert slot["status"] == "valid" and slot["value"] == case["original"]
    slot.update(status="conflict", candidate_value=case["candidate"], validation_error="候选载荷需要确认")
    snapshot["task_state"].pop("payload", None)
    if case["multi"]:
        store["slots"]["water_depth"].update(status="conflict", candidate_value=800., validation_error="水深待确认")
        snapshot["task_state"].pop("water_depth", None)
    dm.load_snapshot(snapshot, resume_draft=True)
    assert dm.slot_store.version == store["store_version"]


def verify(case, slots, state, reply):
    pending = case["action"] in ("keep", "edit")
    assert state.get("equipment_unit_id") == UNIT
    slot = slots["payload"]
    assert (slot["value"] or []) == case["expected"], slot
    assert slot["candidate_value"] == (case["candidate"] if pending else None)
    assert bool(slot["validation_error"]) == pending
    assert slot["status"] == ("conflict" if pending else "valid" if case["expected"] else "missing")
    assert (state.get("payload") or []) == ([] if pending else case["expected"])
    if case["multi"]:
        depth = slots["water_depth"]
        assert depth["status"] == "conflict" and depth["value"] == 300 and depth["candidate_value"] == 800
    else:
        assert state["water_depth"] == case["depth"]
    if case["action"] in ("cancel", "accept") or case["text"] == "当前有哪些工具？":
        assert all(name in reply for name in case["expected"]), reply
    if case["action"] == "cancel":
        assert "未写入任务状态" in reply and "已记录" not in reply, reply
    assert "QA_INTERNAL" not in reply
