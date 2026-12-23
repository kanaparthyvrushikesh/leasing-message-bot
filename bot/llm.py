"""Thin LLM wrapper. The planner only needs `complete_json`, so swapping providers
means writing one small class, not touching the planner."""
import json
import os
from typing import Optional, Protocol


class LLMError(Exception):
    pass


class LLM(Protocol):
    name: str

    def complete_json(self, system: str, user: str) -> dict: ...


class OpenAIChat:
    def __init__(self, model: Optional[str] = None, timeout_s: Optional[float] = None):
        from openai import OpenAI  # imported here so offline mode doesn't need the package

        self.model = model or os.getenv("LLM_MODEL", "gpt-4o-mini")
        self.name = f"openai:{self.model}"
        self.client = OpenAI(
            timeout=timeout_s or float(os.getenv("LLM_TIMEOUT_S", "8")),
            max_retries=1,
        )
        self.last_tokens = None

    def complete_json(self, system: str, user: str) -> dict:
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                temperature=0.2,
                seed=7,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
            )
        except Exception as e:  # timeouts, auth, rate limits - caller decides what to do
            raise LLMError(f"{type(e).__name__}: {e}") from e

        self.last_tokens = resp.usage.total_tokens if resp.usage else None
        try:
            return json.loads(resp.choices[0].message.content)
        except (TypeError, json.JSONDecodeError) as e:
            raise LLMError("model did not return valid JSON") from e


def from_env() -> Optional[LLM]:
    if os.getenv("BOT_OFFLINE") == "1" or not os.getenv("OPENAI_API_KEY"):
        return None
    return OpenAIChat()
