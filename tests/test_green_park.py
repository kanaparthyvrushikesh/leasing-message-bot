from pathlib import Path

from bot.knowledge import load_cases

CASES_FILE = Path(__file__).resolve().parent.parent / "data" / "my_cases.jsonl"


def test_green_park_uses_email_when_sms_not_allowed(offline_planner):
    cases, errors = load_cases(CASES_FILE)
    assert errors == []

    decision = offline_planner.decide(cases[0])
    message = decision.next_message

    assert decision.send
    assert message.channel == "email"  # Ravi prefers SMS but only allowed email
    assert "covered parking" in message.body
    assert "rooftop garden" in message.body
    assert message.cta.link == "https://greenpark.example/tour"