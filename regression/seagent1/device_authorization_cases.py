"""Frozen expectations for selected scripted and browser journeys."""
from pathlib import Path
import json
from regression.seagent1.device_cases import FLEET

OBS, FIRST, SECOND, WORK = (FLEET[i][1] for i in (0, 2, 3, 6))
LIGHT = FLEET[2][2]


DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
