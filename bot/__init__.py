import os
from pathlib import Path

from .knowledge import ExampleStore, load_cases, load_properties
from .llm import from_env
from .planner import Planner

ROOT = Path(__file__).resolve().parent.parent


def build_planner(examples_path=None, properties_path=None, llm="env") -> Planner:
    examples_path = examples_path or os.getenv("EXAMPLES_PATH", ROOT / "sample.jsonl")
    properties_path = properties_path or os.getenv("PROPERTIES_PATH", ROOT / "data" / "properties.json")
    cases, _ = load_cases(examples_path)
    return Planner(
        store=ExampleStore(cases),
        properties=load_properties(properties_path),
        llm=from_env() if llm == "env" else llm,
    )
