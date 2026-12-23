"""Loading cases/property facts, and the labelled-example store the bot learns from."""
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .models import Case


def load_cases(path) -> Tuple[List[Case], List[str]]:
    """Parse a JSONL file. Bad lines are reported, not fatal."""
    cases, errors = [], []
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            cases.append(Case.model_validate_json(line))
        except Exception as e:  # pydantic ValidationError or bad JSON
            errors.append(f"line {n}: {e}")
    return cases, errors


@dataclass
class Property:
    name: str
    short_name: str
    tour_link: Optional[str] = None
    open_tour_days: List[str] = field(default_factory=list)
    amenities: Dict[str, str] = field(default_factory=dict)

    def approved_links(self) -> List[str]:
        return [self.tour_link] if self.tour_link else []


def load_properties(path) -> Dict[str, Property]:
    raw = json.loads(Path(path).read_text())
    return {name: Property(name=name, **cfg) for name, cfg in raw.items()}


def timing_of(case: Case) -> Optional[Tuple[int, int]]:
    """(days after last interaction, local hour) of an example's expected send time."""
    msg = case.expected.next_message if case.expected else None
    if not msg or not case.input.last_interaction or not case.input.timezone:
        return None
    tz = ZoneInfo(case.input.timezone)
    sent = msg.send_at.astimezone(tz)
    last = case.input.last_interaction.astimezone(tz)
    return (sent.date() - last.date()).days, sent.hour


def _move_horizon_days(case: Case) -> Optional[int]:
    ctx = case.input
    if ctx.move_date_target and ctx.last_interaction:
        return (ctx.move_date_target - ctx.last_interaction.date()).days
    return None


class ExampleStore:
    """The labelled records. Everything the bot "knows" about behaviour comes from here."""

    def __init__(self, cases: List[Case]):
        self.cases = [c for c in cases if c.expected is not None]

    def without(self, task_id: str) -> "ExampleStore":
        return ExampleStore([c for c in self.cases if c.task_id != task_id])

    def languages(self) -> set:
        return {c.input.language for c in self.cases}

    def cta_type_for(self, primary_cta: Optional[str]) -> Optional[str]:
        # The constraint says "book_tour" but the labels use "schedule_tour".
        # Take whatever the labels used for the same constraint value.
        seen = Counter(
            c.expected.next_message.cta.type
            for c in self.cases
            if c.expected.next_message and c.expected.next_message.cta
            and c.assertions.constraints.primary_cta == primary_cta
        )
        if seen:
            return seen.most_common(1)[0][0]
        return primary_cta

    def cadence_names(self) -> set:
        return {
            c.expected.next_action.name
            for c in self.cases
            if c.expected.next_action and c.expected.next_action.type == "start_cadence"
        }

    def action_types(self) -> set:
        return {c.expected.next_action.type for c in self.cases if c.expected.next_action}

    def similar(self, case: Case, channel: str, k: int = 2) -> List[Case]:
        def score(ex: Case) -> float:
            s = 0.0
            if ex.persona == case.persona:
                s += 2
            if ex.lifecycle_stage == case.lifecycle_stage:
                s += 1
            if ex.expected.next_message and ex.expected.next_message.channel == channel:
                s += 2
            a, b = set(case.input.profile), set(ex.input.profile)
            if a | b:
                s += len(a & b) / len(a | b)
            h1, h2 = _move_horizon_days(case), _move_horizon_days(ex)
            if h1 is not None and h2 is not None:
                s += 1 / (1 + abs(h1 - h2) / 30)
            return s

        ranked = sorted(
            (ex for ex in self.cases if ex.task_id != case.task_id),
            key=score,
            reverse=True,
        )
        return ranked[:k]
