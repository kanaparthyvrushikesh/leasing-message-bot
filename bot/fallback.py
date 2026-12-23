"""Offline drafting, used when there's no LLM or the LLM output keeps failing checks.

Timing and next action are copied from the closest labelled example. The wording is a
plain template on purpose - it only uses facts we have, so it's safe to send, but it
won't read as well as the model's version.
"""
from calendar import month_name
from typing import Dict, List

from .knowledge import Property, timing_of
from .models import Case


def draft(case: Case, channel: str, profile: Dict, prop: Property, examples: List[Case]) -> dict:
    ref = next(
        (ex for ex in examples if ex.expected.next_message
         and ex.expected.next_message.channel == channel),
        examples[0],
    )
    delay_days, local_hour = timing_of(ref) or (1, 10)

    name = profile.get("first_name")
    hello = f"Hi {name}" if name else "Hi there"
    interests = [prop.amenities[a] for a in profile.get("amenity_interest", [])]

    if channel == "sms":
        days = prop.open_tour_days[:2]
        if days:
            picks = " or ".join(f"{i} for {d}" for i, d in enumerate(days, 1))
            body = (f"{hello}—thanks for your interest in {prop.short_name}! "
                    f"Tours are open this week. Reply {picks}. Reply STOP to opt out.")
            cta = {"options": days}
        else:
            body = (f"{hello}—thanks for your interest in {prop.short_name}! "
                    f"Reply here to set up a tour. Reply STOP to opt out.")
            cta = None
        subject = None
    else:
        subject = f"Tour {prop.short_name}"
        if interests:
            subject += f"—see the {' & '.join(interests)}"
        lines = [f"{hello},"]
        move = case.input.move_date_target
        if move:
            lines.append(f"Planning a move around {month_name[move.month]}? "
                         f"We'd love to show you around {prop.short_name}.")
        else:
            lines.append(f"We'd love to show you around {prop.short_name}.")
        if interests:
            lines.append(f"You mentioned the {' and '.join(interests)} - come see them in person.")
        if prop.tour_link:
            lines.append(f"Book a tour: {prop.tour_link}")
        lines.append("To opt out of these emails, reply STOP.")
        body = "\n".join(lines)
        cta = {"link": prop.tour_link} if prop.tour_link else None

    return {
        "subject": subject,
        "body": body,
        "cta": cta,
        "delay_days": delay_days,
        "local_hour": local_hour,
        # If the example has no action this fails the action check and the case goes to review.
        "next_action": (ref.expected.next_action.model_dump(exclude_none=True)
                        if ref.expected.next_action else {"type": "unknown"}),
        "why": f"template draft; timing and next action taken from {ref.task_id}",
    }
