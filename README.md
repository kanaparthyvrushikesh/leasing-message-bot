# Context-aware message bot

Takes a lead record (profile, consent, preferences, context, constraints) and decides:
whether to message them, on which channel, when, what to say, and what happens next.
The format is the one in `sample.jsonl`.

The short version of the approach: anything that's a rule (consent, send window,
fair housing, PII, approved links) is plain code. The model only writes the message and
proposes timing and next action, using the closest labelled examples as reference. Every
draft is checked before it's returned. If it fails, the model gets one retry, then a
template is used, and if that fails too a person reviews the case.

Data analysis, design decisions and results are in [DESIGN.md](DESIGN.md).

## Running it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Works without an API key (template drafts). To use the LLM, set `OPENAI_API_KEY`
(see `.env.example`).

```bash
python run.py sample.jsonl            # one JSON decision per line
python run.py sample.jsonl --offline -v   # no LLM, print trace lines
python evaluate.py --offline          # leave-one-out eval -> reports/eval_offline.json
python evaluate.py --offline --cases data/edge_cases.jsonl --out reports/eval_edge.json
pytest -q
```

As a service:

```bash
uvicorn app:app --reload
curl -s localhost:8000/decide -H 'content-type: application/json' -d "$(head -1 sample.jsonl)"
```

Or with Docker:

```bash
docker build -t message-bot .
docker run -p 8000:8000 -e OPENAI_API_KEY=... message-bot
```

## Layout

```
bot/models.py      input/output schemas (pydantic)
bot/knowledge.py   loading cases and property facts, example store + similarity
bot/policy.py      consent, channel choice, send window, all safety checks
bot/planner.py     the decision flow and the prompt
bot/fallback.py    template drafts when there's no LLM
bot/llm.py         small OpenAI wrapper (swap providers by writing one class)
data/              property facts and extra edge cases
run.py / evaluate.py / app.py
tests/             policy, planner (with a stub LLM) and API tests
```

## Output

```json
{
  "task_id": "prospect_welcome_day0",
  "send": true,
  "next_message": {"channel": "sms", "send_at": "...", "body": "...", "cta": {...}},
  "next_action": {"type": "start_cadence", "name": "..."},
  "states": ["consent_verified", "fair_housing_check_passed", "brand_style_applied", "..."],
  "reasons": ["channel sms: first consented option in ['sms', 'email']", "..."],
  "source": "llm | fallback | policy",
  "dedupe_key": "..."
}
```

When it doesn't send, `send` is false and `next_action.type` is `no_action` (nothing we're
allowed to use) or `human_review` (we could send, but not safely on our own).

## Known limitations

- Only two labelled records. Channel, CTA and safety come out right, but timing and next
  action don't generalise in leave-one-out. There isn't enough data to learn them.
- LLM mode hasn't been scored here (no key in my environment). It's tested with a stub.
- Message quality is scored with token overlap, which is rough.
- The fair-housing word list is a placeholder for a compliance-owned one.

More in DESIGN.md, section 7.
