#!/usr/bin/env python3
"""CLI explícita para descobrir, revisar e publicar FAQs supervisionadas."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from python.services.supervised_learning import SupervisedLearningService  # noqa: E402


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Gestão supervisionada de FAQs")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("discover")
    review = commands.add_parser("review")
    review.add_argument("suggestion_id")
    review.add_argument("--reviewer", required=True)
    decision = review.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", action="store_true")
    publish = commands.add_parser("publish")
    publish.add_argument("suggestion_id")
    publish.add_argument("--reviewer", required=True)
    publish.add_argument("--code", required=True)
    publish.add_argument("--category", required=True)
    publish.add_argument("--answer", required=True)
    publish.add_argument("--keywords", default="")
    publish.add_argument("--intent-id", default="")
    return root


def main() -> int:
    args = parser().parse_args()
    service = SupervisedLearningService()
    if args.command == "discover":
        result = service.discover()
    elif args.command == "review":
        result = service.review(
            args.suggestion_id,
            approved=args.approve,
            reviewer=args.reviewer,
        )
    else:
        result = service.publish_official(
            args.suggestion_id,
            reviewer=args.reviewer,
            code=args.code,
            category=args.category,
            official_answer=args.answer,
            keywords=args.keywords,
            intent_id=args.intent_id,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

