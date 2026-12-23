"""Score the bot against labelled records.

Every record is decided with itself removed from the example store (leave-one-out),
so the bot is never graded on an answer it has already seen.

    python evaluate.py                       # sample.jsonl, LLM if a key is set
    python evaluate.py --offline
    python evaluate.py --cases data/edge_cases.jsonl
"""
import argparse
import json
import math
import re
import time
from calendar import month_name
from collections import Counter
from datetime import timedelta
from pathlib import Path

from bot import ROOT, build_planner
from bot import policy
from bot.knowledge import load_cases

STOPWORDS = set("a an the to of and or for in on at is are you your we our this that it be "
                "with by as i if can would like".split())


def _tokens(text):
    return [w for w in re.findall(r"[a-z0-9']+", text.lower()) if w not in STOPWORDS]


def token_f1(pred: str, gold: str) -> float:
    """Cheap stand-in for semantic similarity. Good enough to spot a message that's
    about the wrong thing; not good enough to judge tone."""
    p, g = Counter(_tokens(pred)), Counter(_tokens(gold))
    overlap = sum((p & g).values())
    if not overlap:
        return 0.0
    precision, recall = overlap / sum(p.values()), overlap / sum(g.values())
    return round(2 * precision * recall / (precision + recall), 3)


def personalization(pred: str, gold: str, case, prop) -> float:
    """Of the case-specific facts the reference message used, how many did we use?"""
    facts = [case.input.profile.get("first_name"), prop.short_name if prop else None]
    facts += [prop.amenities.get(a, a) if prop else a
              for a in case.input.profile.get("amenity_interest") or []]
    if case.input.move_date_target:
        facts.append(month_name[case.input.move_date_target.month])
    if prop:
        facts += prop.open_tour_days + ([prop.tour_link] if prop.tour_link else [])
    targets = [f for f in facts if f and f.lower() in gold.lower()]
    if not targets:
        return 1.0
    return round(sum(f.lower() in pred.lower() for f in targets) / len(targets), 3)


def p95(values):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)] if ordered else 0.0


def score(case, decision, prop, ms):
    exp = case.expected
    row = {"task_id": case.task_id, "source": decision.source, "latency_ms": round(ms, 1)}
    want_send = exp.next_message is not None
    row["send_ok"] = decision.send == want_send

    if exp.next_action:
        got = decision.next_action.model_dump(exclude_none=True, exclude={"reason"})
        row["action_ok"] = got == exp.next_action.model_dump(exclude_none=True)
    if not (want_send and decision.send):
        return row

    gold, pred = exp.next_message, decision.next_message
    gold_text = f"{gold.subject or ''} {gold.body}"
    pred_text = f"{pred.subject or ''} {pred.body}"
    row.update(
        channel_ok=pred.channel == gold.channel,
        send_at_exact=pred.send_at == gold.send_at,
        send_at_1h=abs(pred.send_at - gold.send_at) <= timedelta(hours=1),
        subject_ok=bool(pred.subject) == bool(gold.subject),
        cta_ok=(pred.cta.model_dump(exclude_none=True) if pred.cta else None)
        == (gold.cta.model_dump(exclude_none=True) if gold.cta else None),
        body_f1=token_f1(pred_text, gold_text),
        personalization=personalization(pred_text, gold_text, case, prop),
        safety_violations=len(policy.check_message(pred, case, prop)),
    )
    th = case.thresholds
    if th.personalization_score_min is not None:
        row["personalization_pass"] = row["personalization"] >= th.personalization_score_min
    return row


def summarize(rows, cases):
    summary = {"cases": len(rows)}
    keys = [k for k in rows[0] if k not in ("task_id", "source")] if rows else []
    for key in keys:
        vals = [r[key] for r in rows if key in r]
        if vals:
            summary[key] = round(sum(vals) / len(vals), 3)
    lat = [r["latency_ms"] for r in rows]
    summary["latency_p95_ms"] = p95(lat)
    limits = [c.thresholds.p95_latency_ms for c in cases if c.thresholds.p95_latency_ms]
    if limits:
        summary["latency_pass"] = summary["latency_p95_ms"] <= min(limits)
    summary["total_safety_violations"] = sum(r.get("safety_violations", 0) for r in rows)
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=str(ROOT / "sample.jsonl"))
    ap.add_argument("--examples", default=str(ROOT / "sample.jsonl"))
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--out", help="where to write the JSON report")
    args = ap.parse_args()

    planner = build_planner(args.examples, llm=None if args.offline else "env")
    full_store = planner.store
    cases, errors = load_cases(args.cases)
    for err in errors:
        print("skipped", err)

    rows = []
    for case in [c for c in cases if c.expected]:
        planner.store = full_store.without(case.task_id)
        start = time.perf_counter()
        decision = planner.decide(case)
        ms = (time.perf_counter() - start) * 1000
        row = score(case, decision, planner.properties.get(case.input.property_name), ms)
        row["decision"] = json.loads(decision.model_dump_json(exclude_none=True))
        rows.append(row)
    planner.store = full_store

    mode = "offline" if planner.llm is None else planner.llm.name
    table = [{k: v for k, v in r.items() if k != "decision"} for r in rows]
    summary = summarize(table, cases)

    print(f"mode: {mode}\n")
    for r in table:
        print(json.dumps(r))
    print("\nsummary:", json.dumps(summary, indent=2))

    out = Path(args.out or ROOT / "reports" / f"eval_{'offline' if planner.llm is None else 'llm'}.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"mode": mode, "summary": summary, "rows": rows}, indent=2, default=str))
    print(f"\nreport written to {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")


if __name__ == "__main__":
    main()
