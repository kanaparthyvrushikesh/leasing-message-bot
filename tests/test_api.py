import os

os.environ["BOT_OFFLINE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402

client = TestClient(app)


def test_health():
    assert client.get("/health").json()["ok"] is True


def test_decide(raw_welcome):
    resp = client.post("/decide", json=raw_welcome)
    assert resp.status_code == 200
    assert resp.json()["next_message"]["channel"] == "sms"


def test_bad_input_is_a_422(raw_welcome):
    raw_welcome["input"]["timezone"] = "Mars/Olympus"
    assert client.post("/decide", json=raw_welcome).status_code == 422


def test_timestamp_without_offset_is_a_422(raw_welcome):
    raw_welcome["input"]["last_interaction"] = "2025-12-08T15:04:00"
    assert client.post("/decide", json=raw_welcome).status_code == 422
