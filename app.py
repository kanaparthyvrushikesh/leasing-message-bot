"""HTTP wrapper around the planner.

    uvicorn app:app --reload
"""
import logging

from fastapi import FastAPI

from bot import build_planner
from bot.models import Case, Decision

logging.basicConfig(level=logging.INFO, format="%(message)s")

app = FastAPI(title="message bot")
planner = build_planner()


@app.get("/health")
def health():
    return {"ok": True, "llm": getattr(planner.llm, "name", None),
            "examples": len(planner.store.cases)}


@app.post("/decide", response_model=Decision, response_model_exclude_none=True)
def decide(case: Case) -> Decision:
    # This only decides. Actually sending (and re-checking consent at send time,
    # using dedupe_key to avoid double sends) belongs to a separate worker.
    return planner.decide(case)
