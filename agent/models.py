"""Model router: maps a tier (small / mid / strong) to a model id, with one-step fallback."""
from __future__ import annotations

import logging
import os

log = logging.getLogger("router")

TIER_ORDER = ["strong", "mid", "small"]
DEFAULT_MODELS = {"small": "claude-haiku-5-5", "mid": "claude-sonnet-5-5", "strong": "claude-opus-5-5"}


def model_for(tier: str) -> str:
    return os.environ.get(f"AGENT_MODEL_{tier.upper()}", DEFAULT_MODELS[tier])


def get_llm(tier: str = "mid"):
    from langchain_anthropic import ChatAnthropic  # imported lazily so rule checks run without it

    return ChatAnthropic(model=model_for(tier), temperature=0)


def complete(tier: str, system: str, human: str) -> str:
    """Plain-text completion. On failure, retries once on the next smaller tier and logs it."""
    tiers = TIER_ORDER[TIER_ORDER.index(tier):][:2]
    last: Exception | None = None
    for t in tiers:
        try:
            out = get_llm(t).invoke([("system", system), ("human", human)]).content
            return out if isinstance(out, str) else str(out)
        except Exception as e:  # noqa: BLE001 - any provider error triggers the fallback
            log.warning("tier %s failed (%s)", t, e)
            last = e
    raise RuntimeError(f"All model tiers failed: {last}")
