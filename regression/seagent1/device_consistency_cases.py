"""Frozen conversation and retry expectations shared by pytest and browser runs."""
from pathlib import Path
import json
from regression.seagent1.device_cases import FLEET, INSPECT, SONAR

OBS, FIRST, SECOND = (FLEET[i][1] for i in (0, 2, 3))
ARM = "五自由度机械臂"


DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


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
