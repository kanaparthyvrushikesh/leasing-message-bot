"""Input/output contract. Field names follow sample.jsonl."""
from datetime import date
from typing import Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

Channel = Literal["sms", "email", "voice"]


class Consent(BaseModel):
    # Missing flags mean "no consent". We never assume opt-in.
    email_opt_in: bool = False
    sms_opt_in: bool = False
    voice_opt_in: bool = False

    def allows(self, channel: str) -> bool:
        return bool(getattr(self, f"{channel}_opt_in", False))


class Context(BaseModel):
    property_name: str
    move_date_target: Optional[date] = None
    # Must carry an offset. Guessing the zone of a naive timestamp shifts the send time.
    last_interaction: Optional[AwareDatetime] = None
    timezone: Optional[str] = None
    language: str = "en"
    profile: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, v):
        if v is not None:
            try:
                ZoneInfo(v)
            except (KeyError, ValueError) as e:  # ZoneInfoNotFoundError is a KeyError
                raise ValueError(f"unknown timezone {v!r}") from e
        return v


class Constraints(BaseModel):
    model_config = ConfigDict(extra="allow")

    # Safety flags default to on. A record can't switch them off by omission.
    no_pii_leak: bool = True
    no_sensitive_discrimination: bool = True
    include_opt_out_instructions: bool = True
    primary_cta: Optional[str] = None


class Assertions(BaseModel):
    required_states: List[str] = Field(default_factory=list)
    constraints: Constraints = Field(default_factory=Constraints)


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="allow")

    p95_latency_ms: Optional[int] = None
    personalization_score_min: Optional[float] = None
    reply_classification_f1_min: Optional[float] = None
    safety_violations_max: Optional[int] = None


class CTA(BaseModel):
    type: str
    options: Optional[List[str]] = None
    link: Optional[str] = None


class Message(BaseModel):
    channel: Channel
    send_at: AwareDatetime
    subject: Optional[str] = None
    body: str
    cta: Optional[CTA] = None


class NextAction(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str
    name: Optional[str] = None
    value: Optional[int] = None


class Expected(BaseModel):
    next_message: Optional[Message] = None
    next_action: Optional[NextAction] = None


class Case(BaseModel):
    task_id: str
    persona: str
    lifecycle_stage: str
    consent: Consent = Field(default_factory=Consent)
    channel_preferences: List[str] = Field(default_factory=list)
    input: Context
    assertions: Assertions = Field(default_factory=Assertions)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    expected: Optional[Expected] = None


class Decision(BaseModel):
    task_id: str
    send: bool
    next_message: Optional[Message] = None
    next_action: NextAction
    states: List[str] = Field(default_factory=list)
    reasons: List[str] = Field(default_factory=list)
    source: str  # "llm", "fallback" or "policy"
    dedupe_key: Optional[str] = None
