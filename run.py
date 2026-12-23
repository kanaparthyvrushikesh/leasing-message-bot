"""Run the bot over a JSONL file and print one decision per line.

    python run.py sample.jsonl
    python run.py sample.jsonl --offline      # no LLM, template drafts only
"""
import argparse
import logging
import sys

from bot import build_planner
from bot.knowledge import load_cases


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--examples", help="labelled JSONL to learn from (default: sample.jsonl)")
    ap.add_argument("--offline", action="store_true", help="don't call the LLM")
    ap.add_argument("-v", "--verbose", action="store_true", help="print trace lines to stderr")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(message)s", stream=sys.stderr)

    planner = build_planner(args.examples, llm=None if args.offline else "env")
    cases, errors = load_cases(args.cases)
    for err in errors:
        print(f"skipped {err}", file=sys.stderr)
    for case in cases:
        print(planner.decide(case).model_dump_json(exclude_none=True))


if __name__ == "__main__":
    main()
