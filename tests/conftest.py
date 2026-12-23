import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot import build_planner  # noqa: E402
from bot.models import Case  # noqa: E402

SAMPLES = [json.loads(line) for line in (ROOT / "sample.jsonl").read_text().splitlines() if line]


@pytest.fixture
def raw_welcome():
    return copy.deepcopy(SAMPLES[0])


@pytest.fixture
def raw_email():
    return copy.deepcopy(SAMPLES[1])


@pytest.fixture
def make_case():
    def _make(raw, **changes):
        raw = copy.deepcopy(raw)
        raw["task_id"] = raw["task_id"] + "_test"  # so it isn't excluded from its own examples
        for path, value in changes.items():
            node = raw
            keys = path.split("__")
            for k in keys[:-1]:
                node = node[k]
            node[keys[-1]] = value
        return Case.model_validate(raw)
    return _make


@pytest.fixture
def offline_planner():
    return build_planner(llm=None)


class StubLLM:
    """Returns canned answers in order and remembers the prompts it got."""
    name = "stub"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def complete_json(self, system, user):
        self.prompts.append(user)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)


@pytest.fixture
def stub_llm():
    return StubLLM
