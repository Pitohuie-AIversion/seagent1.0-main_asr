"""Compare two independent batch0_baseline exports. Never call the application."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
from uuid import UUID


def read_run(folder):
    rows = {}
    generated = {"internal_id": set(), "intent_id": set()}
    for path in sorted(folder.glob("*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        if row["case"] != path.stem:
            raise ValueError(f"{path}: case ID mismatch")
        draft = row["initial"]
        slots = draft["slot_store"]["slots"]
        for slot in slots.values():
            if slot.get("updated_at"):
                # Slot creation uses wall time even under the business clock.
                datetime.fromisoformat(slot["updated_at"])
                slot["updated_at"] = "<wall time>"
        if path.stem.startswith("P"):
            # Publication fixtures deliberately reuse a fixed archived identity.
            if not (draft["task_state"]["intent_id"] == row["dispatch"]["intent_id"]
                    == row["reloaded"]["intent_id"]):
                raise ValueError(f"{path}: publication ID mismatch")
        else:
            day = datetime.fromisoformat(row["clock"]).strftime("%Y%m%d")
            for key, seen in generated.items():
                value = draft["task_state"][key]
                valid = UUID(value).version == 4 if key == "internal_id" else re.fullmatch(rf"TI{day}\d+", value)
                if not valid or value in seen:
                    raise ValueError(f"{path}: invalid or reused {key}")
                if not (slots[key]["value"] == value == row["recovered"][key]):
                    raise ValueError(f"{path}: inconsistent {key} across restore")
                seen.add(value)
                slots[key]["value"] = draft["task_state"][key] = row["recovered"][key] = f"<{key}>"
        rows[path.stem] = row
    if len(rows) != 42 or len(generated["internal_id"]) != 32:
        raise ValueError(f"{folder}: expected 32 draft and 10 publication cases")
    return rows


def compare(before, after):
    left, right = read_run(before), read_run(after)
    if left.keys() != right.keys():
        raise ValueError(f"Different cases: {sorted(left.keys() ^ right.keys())}")
    for case, row in left.items():
        other = right[case]
        for key in sorted(row.keys() | other.keys()):
            if (key not in row or key not in other
                    or json.dumps(row[key], sort_keys=True) != json.dumps(other[key], sort_keys=True)):
                raise ValueError(f"{case}: {key} changed")
    return len(left)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    print(f"{compare(args.before, args.after)} cases matched")
