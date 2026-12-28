"""Grade isolated browser and scenario captures against the frozen worksheets."""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def grade_admin(directory, historical_admin=False):
    admin = json.loads((directory / "admin-replay.json").read_text())
    expected = json.loads((ROOT / "administrator.json").read_text())
    assert len(expected) == 12 and len(admin) >= len(expected)
    if not historical_admin:
        create_turn = expected[4]
        assert create_turn["message"] == "我要创建采油管项目"
        expected[4:5] = [
            dict(message=create_turn["message"], changed=[], version=0, reply_contains=["巡检", "埋设", "采油树"]),
            dict(create_turn, message="我选管缆埋设"),
        ]
        assert admin[5]["values"].get("task_type") == "管缆埋设"
    previous = {}
    for turn, row in zip(expected, admin):
        values = row["values"]
        changed = sorted(k for k in previous.keys() | values.keys() if previous.get(k) != values.get(k))
        assert changed == turn["changed"] and row["version"] == turn["version"], turn["message"]
        assert turn["message"] == row["message"] and all(t in row["reply"] for t in turn["reply_contains"]), turn
        previous = values
    return len(expected)


def grade_complex(directory):
    cases = json.loads((ROOT / "complex.json").read_text())
    assert len(cases) == 14 and sum(len(c["steps"]) for c in cases) == 121
    for index, case in enumerate(cases, 1):
        rows = [json.loads(line) for line in (directory / f"case{index:02}.jsonl").read_text().splitlines()]
        assert len(rows) == len(case["steps"])
        for step, row in zip(case["steps"], rows):
            assert row["no"] == step["no"] and not row["issues"], row["no"]
            assert row["version"] == step["version"] and row["refresh"] == step["refresh"], row["no"]
            assert all(word in row["reply"] for word in step["reply_contains"]), row["no"]
    assert hashlib.sha256((ROOT.parent / "excel_20260831.txt").read_bytes()).hexdigest() == "f6b01dc04af333f4e1fa9388c148ec72cada5a42b0de152d80049c994e8bf394"
    print("PASS Excel mapping 20, complex 14/121")


def grade(directory, historical_admin=False):
    print(f"PASS administrator {grade_admin(directory, historical_admin)} turns")
    grade_complex(directory)


if __name__ == "__main__":
    if "--complex-only" in sys.argv[2:]:
        grade_complex(Path(sys.argv[1]))
    else:
        grade(Path(sys.argv[1]), historical_admin="--historical-admin" in sys.argv[2:])
