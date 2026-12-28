"""Verify the archived sessions or print one original JSONL trace to stdout."""
import argparse
import hashlib
import json
import lzma
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def read_sessions():
    index = json.loads((ROOT / "index.json").read_text())
    with lzma.open(ROOT / "0d58426.jsonl.xz", "rb") as stream:
        for entry in index:
            header = json.loads(stream.readline())
            if header != {"session": entry["session"], "turns": entry["turns"]}:
                raise ValueError(f"Trace index disagrees with archive: {entry['session']}")
            raw = b"".join(stream.readline() for _ in range(entry["turns"]))
            if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                raise ValueError(f"Trace digest mismatch: {entry['session']}")
            yield entry, raw
        if stream.read(1):
            raise ValueError("Unexpected trailing data in trace archive")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", nargs="?", help="e.g. 01-1")
    args = parser.parse_args()
    seen, turns, archives = set(), 0, 0
    for entry, raw in read_sessions():
        key = entry["session"]
        if key in seen:
            raise ValueError(f"Duplicate session: {key}")
        seen.add(key)
        rows = list(map(json.loads, raw.splitlines()))
        if [r["turn"] for r in rows] != list(range(1, entry["turns"] + 1)):
            raise ValueError(f"Missing turn: {key}")
        if bool(rows[-1]["archived"]) != entry["archived"]:
            raise ValueError(f"Incorrect archive outcome: {key}")
        turns += len(rows)
        archives += int(entry["archived"])
        if args.session == key:
            sys.stdout.buffer.write(raw)
    if args.session is not None and args.session not in seen:
        parser.error("Unknown session")
    if args.session is None:
        print(f"{len(seen)} sessions, {turns} turns, {archives} archived")


if __name__ == "__main__":
    main()
