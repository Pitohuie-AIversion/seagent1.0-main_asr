"""Frozen, model-independent expectations for device and linked payload selection."""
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
ROUTES = ("read", "clarify", "partial", "reported")
FIELDS = ("drop", "wrong-id", "wrong-model", "wrong-family", "duplicate", "unknown",
          "mixed", "spurious-name")
