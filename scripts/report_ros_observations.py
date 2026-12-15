"""Summarize read-only ROS field observations from SEAgent service logs."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path


def summarize(lines):
    measurements = defaultdict(dict)
    recoveries = defaultdict(list)
    for line in lines:
        if "ros_link_recovered " in line:
            event = json.loads(line.split("ros_link_recovered ", 1)[1])
            recoveries[event["unit_id"]].append(event["recovery_seconds"])
        if "api_request " not in line:
            continue
        event = json.loads(line.split("api_request ", 1)[1])
        if not (event.get("unit_id") and event.get("observation_applied") is True):
            continue
        key = (event["unit_id"], event["observation_group"], event["observation_source"])
        sampled = datetime.fromisoformat(event["observed_at"])
        received = datetime.fromisoformat(event["observation_received_at"])
        samples = measurements[key]
        samples[sampled] = min(received, samples.get(sampled, received))

    groups = []
    for (unit, group, source), samples in sorted(measurements.items()):
        ordered = sorted(samples)
        receipts = sorted(samples.values())
        intervals = [(second - first).total_seconds() for first, second in zip(ordered, ordered[1:])]
        receipt_gaps = [(second - first).total_seconds() for first, second in zip(receipts, receipts[1:])]
        latency = [(received - sampled).total_seconds() for sampled, received in samples.items()]
        groups.append({"unit_id": unit, "group": group, "source": source, "sample_count": len(samples),
                       "sample_interval_seconds": _stats(intervals), "arrival_delay_seconds": _stats(latency),
                       "receipt_interval_seconds": _stats(receipt_gaps),
                       "longest_receipt_gap_seconds": max(receipt_gaps, default=None),
                       "receipt_gaps_over_five_seconds": sum(gap > 5 for gap in receipt_gaps)})
    return {"observations": groups,
            "link_recovery_seconds": {unit: _stats(values) for unit, values in sorted(recoveries.items())}}


def _stats(values):
    if not values:
        return None
    ordered = sorted(values)
    return {"count": len(ordered), "min": ordered[0], "mean": round(sum(ordered) / len(ordered), 3),
            "p95": ordered[math.ceil(len(ordered) * 0.95) - 1], "max": ordered[-1]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    args = parser.parse_args()

    def lines():
        for log in args.logs:
            with log.open(encoding="utf-8") as handle:
                yield from handle
    print(json.dumps(summarize(lines()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
