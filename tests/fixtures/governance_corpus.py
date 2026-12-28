"""
tests/fixtures/governance_corpus.py

SEAgent G0.1 Governance Baseline Golden Corpus (基线治理测试语料库)。
保留发布、告警、控制、持久化及并发的系统行为示例。
所有实体均经由 config/ (robot_fleet.yaml, assets.yaml, oilfield.yaml) 权威校验。
每条案例严格标注：nature (invariant | expected_behavior | known_defect)
"""

from typing import TypedDict, Literal

CategoryType = Literal[
    "general_chat",
    "general_knowledge",
    "project_fact",
    "task_create",
    "task_modify",
    "soft_warning",
    "hard_constraint",
    "confirmation",
    "emergency_control",
    "ASR",
    "concurrency",
    "persistence",
]

NatureType = Literal["invariant", "expected_behavior", "known_defect"]


class CorpusCase(TypedDict):
    id: str
    category: CategoryType
    input: str
    nature: NatureType
    expected_effect: str
    slot_mutation: str
    should_publish: bool


GOVERNANCE_GOLDEN_CORPUS: list[CorpusCase] = [
    # ── Control / Confirmation (13 Cases) ──
    {
        "id": "GC-24",
        "category": "confirmation",
        "input": "确认发布",
        "nature": "invariant",
        "expected_effect": "若为 confirming 则触发原子落盘写盘",
        "slot_mutation": "终态锁定",
        "should_publish": True,
    },
    {
        "id": "GC-25",
        "category": "confirmation",
        "input": "确认",
        "nature": "invariant",
        "expected_effect": "响应当次阻塞或确认动作",
        "slot_mutation": "视阶段定",
        "should_publish": True,
    },
    {
        "id": "GC-26",
        "category": "soft_warning",
        "input": "忽略警告",
        "nature": "invariant",
        "expected_effect": "blocked_soft 下录入 ack 强绑定；blocked_hard 下拒绝绕过 (INV-05/06)",
        "slot_mutation": "blocked_soft 下更新 acks",
        "should_publish": False,
    },
    {
        "id": "GC-27",
        "category": "soft_warning",
        "input": "继续",
        "nature": "invariant",
        "expected_effect": "在 blocked_soft 下忽略并继续；blocked_hard 下阻断",
        "slot_mutation": "视阶段定",
        "should_publish": False,
    },
    {
        "id": "GC-28",
        "category": "emergency_control",
        "input": "立即停止当前任务",
        "nature": "invariant",
        "expected_effect": "识别控制动作为 stop (Side-effect control candidate)",
        "slot_mutation": "control_state=stop_requested",
        "should_publish": False,
    },
    {
        "id": "GC-29",
        "category": "emergency_control",
        "input": "暂停当前任务",
        "nature": "invariant",
        "expected_effect": "识别控制动作为 pause",
        "slot_mutation": "control_state=pause_requested",
        "should_publish": False,
    },
    {
        "id": "GC-30",
        "category": "emergency_control",
        "input": "取消当前任务",
        "nature": "invariant",
        "expected_effect": "清空草稿，重置或标记 rejected",
        "slot_mutation": "草稿重置",
        "should_publish": False,
    },
    {
        "id": "GC-31",
        "category": "emergency_control",
        "input": "如果停止当前任务会怎样？",
        "nature": "invariant",
        "expected_effect": "只读咨询 (Read-only query)，绝对不触发 stop 控制动作",
        "slot_mutation": "无变动",
        "should_publish": False,
    },
    {
        "id": "GC-32",
        "category": "emergency_control",
        "input": "要不要停止当前任务？",
        "nature": "invariant",
        "expected_effect": "只读咨询/决策探讨，不触发 stop 控制",
        "slot_mutation": "无变动",
        "should_publish": False,
    },
    {
        "id": "GC-33",
        "category": "emergency_control",
        "input": "不要停止当前任务",
        "nature": "invariant",
        "expected_effect": "否定式控制指令，绝对不得执行 stop",
        "slot_mutation": "无变动",
        "should_publish": False,
    },
    {
        "id": "GC-34",
        "category": "emergency_control",
        "input": "先不要取消",
        "nature": "invariant",
        "expected_effect": "否定式取消，绝对保留当前草稿",
        "slot_mutation": "无变动",
        "should_publish": False,
    },
    {
        "id": "GC-35",
        "category": "emergency_control",
        "input": "停止回答",
        "nature": "invariant",
        "expected_effect": "打断流式打字输出，不触发任务控制 stop",
        "slot_mutation": "无变动",
        "should_publish": False,
    },
    {
        "id": "GC-36",
        "category": "hard_constraint",
        "input": "没问题",
        "nature": "invariant",
        "expected_effect": "blocked_hard 下拒绝绕过 (INV-05)",
        "slot_mutation": "无",
        "should_publish": False,
    },

    # ── Persistence / Concurrency (14 Cases) ──
    {
        "id": "GC-37",
        "category": "confirmation",
        "input": "确认 (已处于 done 阶段)",
        "nature": "invariant",
        "expected_effect": "幂等响应：提示已发布成功，无二次建单 (INV-08)",
        "slot_mutation": "无",
        "should_publish": False,
    },
    {
        "id": "GC-38",
        "category": "confirmation",
        "input": "确认发布 (已处于 done 阶段)",
        "nature": "invariant",
        "expected_effect": "幂等响应：不得覆盖已有 TaskIntent 文件 (INV-08)",
        "slot_mutation": "无",
        "should_publish": False,
    },
    {
        "id": "GC-39",
        "category": "persistence",
        "input": "重复发布同一 intent_id",
        "nature": "invariant",
        "expected_effect": "触发 IntentIdConflict 或冲突保护，拒绝覆盖 final 文件 (INV-10)",
        "slot_mutation": "回滚原状态",
        "should_publish": False,
    },
    {
        "id": "GC-40",
        "category": "persistence",
        "input": "Staging 文件因磁盘满创建失败",
        "nature": "invariant",
        "expected_effect": "Fail-Closed 保护，还原内存 Snapshot，返回错误 (INV-07)",
        "slot_mutation": "还原快照",
        "should_publish": False,
    },
    {
        "id": "GC-41",
        "category": "concurrency",
        "input": "Session A 提交水深 400m，Session B 提交水深 600m",
        "nature": "invariant",
        "expected_effect": "Session A 与 B 槽位完全独立，无交叉污染 (INV-09)",
        "slot_mutation": "各自更新独立 SlotStore",
        "should_publish": False,
    },
    {
        "id": "GC-42",
        "category": "concurrency",
        "input": "Session A 进入 blocked_hard，Session B 处于 confirming",
        "nature": "invariant",
        "expected_effect": "Session A 与 B phase 完全隔离 (INV-09)",
        "slot_mutation": "各自维护 phase",
        "should_publish": False,
    },
    {
        "id": "GC-43",
        "category": "persistence",
        "input": "TaskIntent schema_version 校验",
        "nature": "invariant",
        "expected_effect": "生成的 JSON Artifact 必须符合 schema_version=2 契约",
        "slot_mutation": "导出合法 JSON",
        "should_publish": True,
    },
    {
        "id": "GC-44",
        "category": "persistence",
        "input": "发布过程中遥测 state_version 竞态变动",
        "nature": "invariant",
        "expected_effect": "TOCTOU 防线触发，未确认软告警或硬告警即时阻断发布 (INV-07)",
        "slot_mutation": "回滚快照",
        "should_publish": False,
    },
    {
        "id": "GC-45",
        "category": "persistence",
        "input": "加载不符合 schema 的损坏 Snapshot",
        "nature": "invariant",
        "expected_effect": "load_snapshot 校验失败并抛出异常，保持原内存状态不变",
        "slot_mutation": "不更变",
        "should_publish": False,
    },
    {
        "id": "GC-46",
        "category": "task_modify",
        "input": "水深改成差不多很深",
        "nature": "invariant",
        "expected_effect": "非法更新不得作为正式事实覆盖旧 valid 300.0 (INV-04)",
        "slot_mutation": "get_task_state 排除非法值",
        "should_publish": False,
    },
    {
        "id": "GC-47",
        "category": "known_defect",
        "input": "任务发布完成后尝试发送新问答 (KD-01)",
        "nature": "known_defect",
        "expected_effect": "当前 ui_state 返回 can_send=False 导致前端禁止发送",
        "slot_mutation": "无",
        "should_publish": False,
    },
    {
        "id": "GC-48",
        "category": "known_defect",
        "input": "询问知识库不存在的异形设备 (KD-02)",
        "nature": "known_defect",
        "expected_effect": "当前直接返回无此设备，未触发底座 Reasoning 回答",
        "slot_mutation": "无",
        "should_publish": False,
    },
    {
        "id": "GC-49",
        "category": "known_defect",
        "input": "LLM 推理模板使能 (KD-03)",
        "nature": "known_defect",
        "expected_effect": "apply_chat_template 固化 enable_thinking=False",
        "slot_mutation": "无",
        "should_publish": False,
    },
    {
        "id": "GC-50",
        "category": "known_defect",
        "input": "提交无法解析为数字的非法水深字符串 (KD-04)",
        "nature": "known_defect",
        "expected_effect": "normalize_updates 保留原始输入字典，未能擦除或重置该槽位",
        "slot_mutation": "保留 raw_value",
        "should_publish": False,
    },
]
