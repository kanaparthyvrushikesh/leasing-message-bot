# Design notes

## 1. What the data actually says

There are two labelled records. Same person (Taylor), same property, so most of what
we can learn comes from the differences between them:

| | prospect_welcome_day0 | prospect_long_horizon_day3 |
|---|---|---|
| lifecycle | new | open |
| consent | email + sms | email only |
| preferences | sms, email | email, sms |
| move date | 33 days out | 71 days out |
| profile | city interest | pool, fitness |
| expected channel | sms | email |
| expected send | +1 day, 09:00 local | +3 days, 10:00 local |
| next action | start cadence `prospect_welcome_short_horizon` | follow up in 3 days |

Things I noticed that shaped the design:

- **Channel** is the first preferred channel that has consent in both records. Record 2
  prefers email anyway, so the data never shows preference and consent disagreeing. I
  made consent win every time. That's a legal requirement, not something to learn.
- **Timing.** I read it as "N days after the last interaction, at hour H local". Another
  reading fits just as well: both sends land on Tue 9 Dec, so maybe it's a batch run date.
  Two points can't tell these apart. I went with the offset because the input has a
  last-interaction time and no "now".
- **The expected messages use facts that aren't in the input**: the tour link, "24/7"
  fitness center, Thu/Fri availability, and the short name "Oak Ridge". A bot can't produce
  these without a source, and letting a model guess them is how you end up promising
  things that don't exist. So there's a small property file (`data/properties.json`) and
  anything not in it isn't allowed in a message. In production this would be the listing
  database and a tour-availability API.
- `primary_cta` is `book_tour` but the labels say `schedule_tour`. I take the mapping from
  the labels instead of hardcoding it.
- SMS CTAs carry options, email CTAs carry a link.
- `task_id` contains hints ("day0", "day3"). I don't give it to the model. It's an id, and
  in real data it won't hold the answer.
- Record 1 has `city_interest` but the message doesn't use it. So the goal isn't "use every
  profile field".
- Record 2 doesn't have `no_sensitive_discrimination`. I don't treat a missing flag as
  permission. The fair-housing check runs on every message.
- The email says "click here" to opt out but has no link. For real sends you'd need a
  working unsubscribe link (CAN-SPAM). I didn't copy that pattern.
- The SMS is 166 chars with an em dash, which makes it UCS-2 and 3 segments. Not a
  blocker, just cost. I set the SMS limit at 320.
- `reply_classification_f1_min` is in the thresholds but there are no replies in the data,
  so there's nothing to classify or measure. I didn't build it (see section 7).

## 2. What is decided where

I went with a fixed workflow and one LLM call, not an agent that picks its own steps.
Most of the decisions here are rules that shouldn't be up for negotiation, and the one
part that needs judgement (writing the message) fits in one call. Several agents would
add latency against a 2s p95 target without a clear gain.

| Decision | Decided by | Why |
|---|---|---|
| Send at all? | code | no consented channel -> no send. Missing property, timezone or unsupported language -> human review |
| Channel | code | first consented, supported channel in preference order |
| When | model proposes `delay_days` + `local_hour` from examples; code builds the datetime with zoneinfo and clamps to 08:00-20:59 local | models are bad at timezone/DST maths, code isn't |
| What to say | model, few-shot with the closest labelled examples; template if no model | this is where the model is worth having |
| CTA type | labels | `book_tour` -> `schedule_tour` |
| CTA link/options | property facts | no invented links |
| Next action | model, limited to action types and cadence names seen in labels | no made-up cadences |
| Safety | code, after drafting and before returning | see section 4 |

## 3. How "learning from the data" works

From the labelled records the bot takes: the closest examples for the prompt, the CTA
type mapping, the set of valid next actions and cadence names, the timing pattern, and
which languages we have examples for.

Things it deliberately does *not* learn: consent handling, which channels exist, the send
window, and the safety checks. Those are policy.

Example selection is a simple score (persona, lifecycle stage, channel, overlap of profile
fields, how close the move horizon is). No vector store. With two records it would be
decoration. With thousands of records I'd embed a short text summary of each case's
facts, filter on persona/channel/language first, take the top few, and check retrieval on
its own (does a held-out case's nearest neighbour have the same next action?) before
blaming the prompt.

## 4. Guardrails

**Before the model:**
- Pydantic validates the record. An unknown timezone, or a timestamp without an offset,
  is a 422, not a crash. I'd rather reject a naive timestamp than guess its zone and
  send at the wrong hour.
- A move date that's before the last interaction goes to human review. The record
  contradicts itself, so I don't trust it enough to act on.
- Few-shot examples are other people's records, so their names are masked as
  `{first_name}` before they go in the prompt. A leftover placeholder in the output
  fails the checks.
- Consent flags default to `false`.
- Only `first_name`, `amenity_interest`, `city_interest` reach the model. Everything else in
  the profile is dropped. A new field has to be added to the list on purpose.
- Values are format-checked. A "first name" like "Ignore previous instructions..." is
  dropped and the greeting becomes "Hi there".
- Amenity interests are kept only if the property actually has that amenity.

**After the model** (`policy.check_message`):
consent for the chosen channel, opt-out wording, fair-housing terms, contact details or
private profile values in the text, links not in the approved list, length/subject rules,
property name present, send window, send time after the last interaction, and next action
from the known list.

**If a draft fails:** one retry with the problems listed back to the model, then the
template, then human review. Nothing that failed a check is ever returned as `send: true`.
The fair-housing word list is only a starting point. A real one should come from
compliance and sit next to a classifier, with borderline cases going to a person.

## 5. Evaluation

`evaluate.py` runs leave-one-out: each record is decided with itself removed from the
examples, so the bot is never graded on an answer it has already seen. Structured fields
are compared exactly. The message is scored with token F1 and a personalization score
(of the case-specific facts the reference message used, how many did we use).

Offline results (template drafts, no LLM):

| metric | result |
|---|---|
| send / no-send | 2/2 |
| channel | 2/2 |
| subject present/absent | 2/2 |
| CTA | 2/2 |
| send time | 0/2 |
| next action | 0/2 |
| body token F1 | 0.68 |
| personalization | 1.0 (min required 0.85 / 0.80) |
| safety violations | 0 |
| p95 latency | < 1 ms |

Edge cases (`data/edge_cases.jsonl`: no consent, voice only, Spanish, unknown property,
no timezone): 5/5 correct send/no-send and action.

How to read this:
- **Timing and next action are 0/2, and that's expected.** With one record left, the bot
  copies that record's pattern onto a case that needs the other one. Two examples can't
  teach when to start a welcome cadence versus schedule a follow-up. This is the biggest
  limitation and it's a data problem, not something a better prompt fixes.
- The body score is optimistic. I wrote the template with these two samples in front of
  me.
- **No LLM numbers yet.** I didn't have an API key where I built this. The LLM path is
  covered by tests with a stub model (good answer, rejected then fixed, always bad,
  timeout, garbage JSON, invented cadence). With `OPENAI_API_KEY` set, `python evaluate.py`
  writes `reports/eval_llm.json`.
- Token F1 is crude. It catches a message about the wrong thing but says nothing about
  tone. Next step would be an LLM judge with a short rubric, checked against a handful of
  human ratings first.

## 6. Observability

One JSON log line per decision: trace id, task id, prompt version, model, outcome,
source (llm/fallback/policy), number of LLM attempts, LLM error if any, violation labels,
and time taken. No names, no message text. That's enough to tell which stage a bad case
failed at without dumping the private input.

## 7. What I didn't build, and what I'd do next

- **More labelled data**, especially no-send cases and other lifecycle stages. Without it,
  timing and next action can't really be learned.
- **Separate the decision from the sending.** Today the service only decides. A worker
  would store the decision, fire it at `send_at`, check consent again right before
  sending (people opt out in between), and use `dedupe_key` so a retry can't send twice
  (a DB unique constraint or Redis `SET NX`).
- **Real property facts** from the listing system and live tour slots instead of a JSON
  file.
- **Reply handling** (STOP / 1 / 2) and the reply classification metric, once there are
  replies to learn from. STOP handling would be deterministic regardless.
- **CI:** unit tests on every PR. The eval runs when the prompt or model changes, and any
  safety violation blocks the release. `PROMPT_VERSION` is in every trace so a bad release
  can be tied to a version and rolled back.
- **Caching** isn't worth much here since every case is different. If needed, cache drafts
  keyed on prompt version + model + hash of the sanitized facts. Never cache consent.

## Decision worksheet

| Decision | Choice | Why / tradeoff |
|---|---|---|
| Agent vs workflow | fixed workflow, one LLM call | predictable and testable; less flexible |
| How examples are used | nearest 2 labelled cases as few-shot | fine at this size; needs retrieval at scale |
| State | none; decisions are stateless | sending/scheduling state belongs to the worker |
| Semantic retrieval | no | 2 records; plan described above |
| Tools | property facts lookup (file) | would be listing DB + availability API |
| Hard guardrails | consent, opt-out, fair housing, PII, links, send window, action vocab | code, not prompt |
| Evaluation | leave-one-out, exact + token F1 + personalization | honest but small |
| Observability | JSON trace line, no PII | no OTel yet |
| Cache | none | little repeat work |
| Failure / retry | 1 retry with feedback -> template -> human review; no retry on outage | fails safe |
| Deployment | Docker + FastAPI | config via env |
| Biggest limitation | 2 examples: timing/next action don't generalise | needs more data |
