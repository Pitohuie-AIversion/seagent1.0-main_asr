"""Rebuild derived review data and synchronize business-number high-water marks."""

import argparse
from datetime import datetime, timezone
import json

from src.dispatch_journal import DispatchJournal
from src.id_sequence import reconcile_daily_task_sequence
from src.knowledge_retriever import KnowledgeBase
from src.result_paths import get_history_dir, get_task_dir
from src.review_events import backfill_review_index, compare_review_index
from src.task_time import task_instant


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review-index")
    review.add_argument("--rebuild", action="store_true")
    review.add_argument("--at", type=task_instant, help="ISO timestamp for comparing both scans")
    numbers = commands.add_parser("task-number")
    numbers.add_argument("--date", required=True, metavar="YYYYMMDD")
    args = parser.parse_args()

    schemas = KnowledgeBase().task_schemas
    task_dir = get_task_dir(create=False)
    if args.command == "review-index":
        now = args.at if args.at is not None else datetime.now(timezone.utc)
        journal = DispatchJournal(task_dir)
        if args.rebuild:
            journal.reset_review_index()
        entries, deferred = backfill_review_index(journal, schemas)
        comparison = compare_review_index(journal, schemas, now)
        print(json.dumps({"backfilled": entries, "deferred": deferred, **comparison}, ensure_ascii=False))
        return int(bool(deferred or any(comparison[key] for key in ("missing", "unexpected", "unreadable"))))

    templates = schemas.get("task_templates", {})
    highest = reconcile_daily_task_sequence(
        args.date, 3, [(task_dir, "task_id"), (get_history_dir(create=False), "task_id")],
        allowed_prefixes=[template.get("code") for template in templates.values() if template.get("code")],
    )
    print(json.dumps({"date": args.date, "highest_sequence": highest, "next_sequence": highest + 1}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
