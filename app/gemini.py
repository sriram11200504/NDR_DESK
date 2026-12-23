"""One small door to Gemini: short time limits, a backup model, cost records.

A busy model answers 503 or hangs for 30 seconds. A customer cannot wait for that, so each attempt has
a few seconds, the next model is tried at once, and a model that hung goes to the back of the queue for a while.
Callers must work without an answer: every failure returns None.
"""
import asyncio
import json
import logging
import time

from google import genai
from google.genai import types

from . import config, db
from .dates import iso, utcnow

log = logging.getLogger("gemini")
REST_SECONDS = 30
_client: genai.Client | None = None
_resting: dict[str, float] = {}


def enabled() -> bool:
    return bool(config.GEMINI_API_KEY)


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=config.GEMINI_API_KEY, http_options=types.HttpOptions(
            timeout=15_000, retry_options=types.HttpRetryOptions(attempts=1)))  # our own limit below is shorter
    return _client


def _cost_inr(model: str, tokens_in: int, tokens_out: int) -> float:
    price_in, price_out = config.LLM_PRICES.get(model, max(config.LLM_PRICES.values()))
    return (tokens_in * price_in + tokens_out * price_out) / 1e6 * config.USD_INR


async def ask(conv_id: str, system: str, prompt: str, schema: dict, seconds: float, masked: str) -> dict | list | None:
    """JSON answer from the first model that gives one. `prompt` and `masked` must already be masked."""
    for model in sorted(config.LLM_MODELS, key=lambda m: _resting.get(m, 0) > time.monotonic()):  # resting models go last
        try:
            response = await asyncio.wait_for(_get_client().aio.models.generate_content(
                model=model, contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system, max_output_tokens=8000, store=False,
                    response_mime_type="application/json", response_json_schema=schema,
                    thinking_config=types.ThinkingConfig(thinking_level=config.LLM_THINKING_LEVEL))), seconds)
            body = response.text or ""  # empty when a safety filter blocked the reply
            usage = response.usage_metadata or types.GenerateContentResponseUsageMetadata()
            tokens_in = usage.prompt_token_count or 0
            tokens_out = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)  # thinking is billed as output
            db.insert("llm_calls", conversation_id=conv_id, model=model, masked_text=masked, result=body, input_tokens=tokens_in,
                      output_tokens=tokens_out, cost_inr=_cost_inr(model, tokens_in, tokens_out), at=iso(utcnow()))
            return json.loads(body)
        except Exception as err:  # API, network or bad JSON: optional help must never break the chat
            log.warning("%s failed: %s %s", model, type(err).__name__, getattr(err, "code", ""))
            if isinstance(err, TimeoutError):
                _resting[model] = time.monotonic() + REST_SECONDS
    return None
