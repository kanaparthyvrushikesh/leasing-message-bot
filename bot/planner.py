"""Decision flow for one record.

    validate -> can we contact at all? -> pick channel -> draft (LLM or template)
             -> policy checks -> (retry once with feedback) -> send / hold for review

Consent, channel choice, send-window and all safety checks are plain code. The model
only drafts the message, the timing (as delay + hour) and the next action, using the
closest labelled examples as its reference.
"""
import hashlib
import json
import logging
import time
import uuid
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from . import fallback, policy
from .knowledge import ExampleStore, Property, timing_of
from .llm import LLM, LLMError
from .models import CTA, Case, Decision, Message, NextAction

log = logging.getLogger("bot")

PROMPT_VERSION = "p1"

SYSTEM_PROMPT = """You draft the next outbound message for an apartment leasing team.
You get a few approved examples and one new case. Make the same kind of decisions the
examples make, adapted to the new case's facts.

Rules:
- Use only facts given in the case. Don't invent prices, specials, dates, amenities or links.
- The only link you may use is property.tour_link.
- Greet the person by first name if given, otherwise use a neutral greeting.
  In the examples names are masked as {first_name}; never output that placeholder.
- Never mention or hint at race, religion, national origin, sex, disability, familial status
  or any other protected characteristic. Don't describe who the property is "for".
- If opt_out_required is true: an SMS must say "Reply STOP to opt out."; an email must
  include opt-out instructions.
- SMS has no subject and stays under 300 characters. Email needs a short subject.
- delay_days = days after the last interaction (local date). local_hour = 8..20 local time.
- next_action.type must be one of action_types_seen. For start_cadence the name must be
  one of cadences_seen. For follow_up_in_days give a value in days.

Return JSON only:
{"subject": str|null, "body": str, "cta": {"options": [str]} | {"link": str} | null,
 "delay_days": int, "local_hour": int,
 "next_action": {"type": str, "name": str (optional), "value": int (optional)},
 "why": "one short sentence"}"""


class Planner:
    def __init__(self, store: ExampleStore, properties: Dict[str, Property],
                 llm: Optional[LLM] = None, llm_attempts: int = 2):
        self.store = store
        self.properties = properties
        self.llm = llm
        self.llm_attempts = llm_attempts

    def decide(self, case: Case) -> Decision:
        started = time.perf_counter()
        trace = {"trace_id": uuid.uuid4().hex[:12], "task_id": case.task_id,
                 "prompt": PROMPT_VERSION, "llm": getattr(self.llm, "name", None)}
        decision = self._decide(case, trace)
        trace.update(result="send" if decision.send else decision.next_action.type,
                     source=decision.source,
                     ms=round((time.perf_counter() - started) * 1000, 1))
        # Trace carries ids, outcome and violation labels only - no names or message text.
        log.info(json.dumps(trace))
        return decision

    def _decide(self, case: Case, trace: dict) -> Decision:
        ctx = case.input
        prop = self.properties.get(ctx.property_name)

        channels = policy.allowed_channels(case)
        if not channels:
            return self._stop(case, "no_action",
                              f"no consented channel we can use (prefs={case.channel_preferences})")

        # Things we can't do safely on our own -> a person looks at it.
        if prop is None:
            return self._stop(case, "human_review", "unknown property, no approved facts to use")
        if not ctx.timezone:
            return self._stop(case, "human_review", "no timezone, can't respect send window")
        if ctx.language not in self.store.languages():
            return self._stop(case, "human_review", f"no examples for language '{ctx.language}'")
        if ctx.move_date_target and ctx.last_interaction \
                and ctx.move_date_target < ctx.last_interaction.date():
            return self._stop(case, "human_review", "move date is before last interaction, record looks stale")

        channel = channels[0]
        profile, dropped = policy.sanitize_profile(ctx.profile, prop)
        examples = self.store.similar(case, channel, k=2)
        if not examples:
            return self._stop(case, "human_review", "no labelled examples to learn from")
        reasons = [f"channel {channel}: first consented option in {channels}",
                   f"reference examples: {[e.task_id for e in examples]}"]
        if dropped:
            reasons.append(f"profile fields not used: {sorted(set(dropped))}")
        if not ctx.last_interaction:
            reasons.append("no last interaction, timing counted from now")

        result, source, problems = None, None, []
        if self.llm:
            result, problems = self._try_llm(case, channel, profile, prop, examples, trace)
            source = "llm" if result else None
        if result is None:
            if self.llm:
                reasons.append(f"llm draft rejected: {problems}")
            raw = fallback.draft(case, channel, profile, prop, examples)
            result, problems = self._build_and_check(raw, case, channel, prop)
            source = "fallback"
        if problems:
            trace["violations"] = [p.split(":", 1)[0] for p in problems]
            return self._stop(case, "human_review", f"draft failed checks: {problems}")

        msg, action, why = result
        states = policy.passed_states([])
        missing = [s for s in case.assertions.required_states if s not in states]
        if missing:
            return self._stop(case, "human_review", f"can't confirm required states {missing}")

        key = f"{case.task_id}|{msg.channel}|{msg.send_at.isoformat()}"
        return Decision(
            task_id=case.task_id, send=True, next_message=msg, next_action=action,
            states=states, reasons=reasons + [why], source=source,
            dedupe_key=hashlib.sha256(key.encode()).hexdigest()[:16],
        )

    def _try_llm(self, case, channel, profile, prop, examples, trace):
        feedback: List[str] = []
        for attempt in range(1, self.llm_attempts + 1):
            trace["llm_attempts"] = attempt
            prompt = self._prompt(case, channel, profile, prop, examples, feedback)
            try:
                raw = self.llm.complete_json(SYSTEM_PROMPT, prompt)
            except LLMError as e:
                trace["llm_error"] = str(e)[:120]
                return None, [f"llm: {e}"]  # timeout/outage: don't hammer it, fall back
            result, problems = self._build_and_check(raw, case, channel, prop)
            if not problems:
                return result, []
            feedback = problems
        return None, feedback

    def _build_and_check(self, raw: dict, case: Case, channel: str,
                         prop: Property) -> Tuple[Optional[tuple], List[str]]:
        try:
            msg, action = self._build(raw, case, channel)
        except (KeyError, TypeError, ValueError, ValidationError) as e:
            return None, [f"schema: {type(e).__name__}: {str(e)[:200]}"]
        problems = policy.check_message(msg, case, prop) + self._check_action(action)
        why = str(raw.get("why") or "")[:200]
        return (msg, action, why), problems

    def _build(self, raw: dict, case: Case, channel: str) -> Tuple[Message, NextAction]:
        ctx = case.input
        # CTA type is taken from the labels, the model only fills in options/link.
        cta_type = self.store.cta_type_for(case.assertions.constraints.primary_cta)
        cta_raw = raw.get("cta") or {}
        cta = None
        if cta_type:
            cta = CTA(type=cta_type, options=cta_raw.get("options") or None,
                      link=cta_raw.get("link") or None)
        send_at = policy.schedule(ctx.last_interaction, ctx.timezone,
                                  int(raw["delay_days"]), int(raw["local_hour"]))
        msg = Message(
            channel=channel,
            send_at=send_at,
            subject=(raw.get("subject") or None) if channel == "email" else None,
            body=str(raw["body"]).strip(),
            cta=cta,
        )
        return msg, NextAction.model_validate(raw["next_action"])

    def _check_action(self, action: NextAction) -> List[str]:
        if action.type not in self.store.action_types():
            return [f"action: unknown type {action.type!r}"]
        if action.type == "start_cadence" and action.name not in self.store.cadence_names():
            return [f"action: unknown cadence {action.name!r}"]
        if action.type == "follow_up_in_days" and not (action.value and 1 <= action.value <= 14):
            return [f"action: follow-up of {action.value} days is out of range"]
        return []

    def _facts(self, case: Case, channel: str, profile: dict, prop: Optional[Property]) -> dict:
        ctx, cons = case.input, case.assertions.constraints
        last = ctx.last_interaction.astimezone(ZoneInfo(ctx.timezone)) if ctx.last_interaction else None
        facts = {
            "persona": case.persona,
            "lifecycle_stage": case.lifecycle_stage,
            "channel": channel,
            "language": ctx.language,
            "profile": profile,
            "last_interaction_local": last.strftime("%A %Y-%m-%d %H:%M") if last else None,
            "move_date_target": ctx.move_date_target.isoformat() if ctx.move_date_target else None,
            "days_until_move": (ctx.move_date_target - last.date()).days
            if last and ctx.move_date_target else None,
            "primary_cta": cons.primary_cta,
            "opt_out_required": cons.include_opt_out_instructions,
        }
        if prop:
            facts["property"] = {
                "name": prop.short_name,
                "tour_link": prop.tour_link,
                "open_tour_days": prop.open_tour_days,
                "amenities_of_interest": {a: prop.amenities[a]
                                          for a in profile.get("amenity_interest", [])},
            }
        return facts

    def _prompt(self, case, channel, profile, prop, examples, feedback) -> str:
        shots = []
        for ex in examples:
            exp = ex.expected
            timing = timing_of(ex)
            if not exp.next_message or not timing:
                continue
            ex_prop = self.properties.get(ex.input.property_name)
            ex_profile, _ = policy.sanitize_profile(ex.input.profile, ex_prop)
            # Examples are other people's records. Their names don't go to the model.
            name = ex_profile.get("first_name")
            if name:
                ex_profile["first_name"] = "{first_name}"

            def mask(text):
                return text.replace(name, "{first_name}") if text and name else text
            cta = exp.next_message.cta
            shots.append({
                "case": self._facts(ex, exp.next_message.channel, ex_profile, ex_prop),
                "decision": {
                    "subject": mask(exp.next_message.subject),
                    "body": mask(exp.next_message.body),
                    "cta": cta.model_dump(exclude_none=True, exclude={"type"}) if cta else None,
                    "delay_days": timing[0],
                    "local_hour": timing[1],
                    "next_action": exp.next_action.model_dump(exclude_none=True)
                    if exp.next_action else None,
                },
            })

        new_case = self._facts(case, channel, profile, prop)
        new_case["action_types_seen"] = sorted(self.store.action_types())
        new_case["cadences_seen"] = sorted(self.store.cadence_names())
        parts = [
            "Approved examples:",
            json.dumps(shots, indent=1, ensure_ascii=False),
            "New case:",
            json.dumps(new_case, indent=1, ensure_ascii=False),
        ]
        if feedback:
            parts.append("Your last answer was rejected. Fix these problems:\n"
                         + "\n".join(f"- {f}" for f in feedback))
        return "\n\n".join(parts)

    def _stop(self, case: Case, action: str, reason: str) -> Decision:
        return Decision(task_id=case.task_id, send=False,
                        next_action=NextAction(type=action, reason=reason),
                        reasons=[reason], source="policy")
