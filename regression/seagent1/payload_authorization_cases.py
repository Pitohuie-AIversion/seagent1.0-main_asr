"""Dialogue-level tool authorization cases with independent model faults and expected lists."""
from pathlib import Path
import json
OBS, LIGHT, CRAWLER = "OBSROV-75-001", "LROV-150-001", "CRAWLER-1600-001"
MULTI, SIDE, LASER = "多波束声呐系统", "侧扫声呐系统", "激光标尺"


DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
