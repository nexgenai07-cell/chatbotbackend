# PATH: apps/ai/multi_agent/router.py
"""
MODEL ROUTER: which model answers, which provider may see the data, how long a message may take, what it cost.

.env (all optional)
  NEXGEN_MODEL           main paid model
  NEXGEN_MODEL_SIMPLE    cheaper paid model for small jobs (sorting, spelling, translating)
  AI_MODELS_SIMPLE       a,b,c   full list for small jobs, first one first
  AI_MODELS_STRONG       a,b,c   full list for comparisons, advice, reports and admin work
  AI_PRIVATE_PROVIDERS   nexgen  providers that may see logged-in customer and admin data
  AI_TURN_SECONDS        25      all model calls of one message together
  AI_PRICES              {"model": [input, output]}   US dollars per 1M tokens, added to model_prices.json

Privacy rule: a message is PRIVATE unless code marks it public. Private calls to a provider outside
AI_PRIVATE_PROVIDERS are refused inside ai_client, so no caller can get around it.
"""
import contextlib
import contextvars
import json
import os
import time
from functools import lru_cache
from pathlib import Path

FREE = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "openai/gpt-oss-120b")

_public = contextvars.ContextVar("ai_public_data", default=False)     # the safe answer is the default
_deadline = contextvars.ContextVar("ai_turn_deadline", default=None)


class ProviderNotAllowed(RuntimeError):
    """This provider may not see private data."""


class OutOfTime(RuntimeError):
    """The time for this message is used up."""


def _list(name):
    return [m.strip() for m in os.getenv(name, "").split(",") if m.strip()]


def private_providers():
    return set(_list("AI_PRIVATE_PROVIDERS")) or {"nexgen"}


def is_private():
    return not _public.get()


def provider_allowed(provider):
    return _public.get() or provider in private_providers()


@contextlib.contextmanager
def turn(user=None, text="", channel="customer", history=None):
    """
    One chat message. Public only for a guest (or an anonymous policy question) whose text AND earlier messages hold
    no personal data.
    """
    from .. import authz, sensitive
    said = " ".join([str(text)] + [str(getattr(m, "content", "")) for m in (history or [])[-20:]])
    public = channel == "customer" and authz.role_of(user) == authz.GUEST and not sensitive.detect(said, names=False)
    try:
        seconds = float(os.getenv("AI_TURN_SECONDS", "25"))
    except ValueError:
        seconds = 25.0
    tokens = _public.set(public), _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _public.reset(tokens[0])
        _deadline.reset(tokens[1])


@contextlib.contextmanager
def public_text(text):
    """For one call that carries ONLY this text and public store data (no history, no account data)."""
    from .. import sensitive
    token = _public.set(_public.get() or not sensitive.detect(text, names=True))
    try:
        yield
    finally:
        _public.reset(token)


@contextlib.contextmanager
def private():
    token = _public.set(False)
    try:
        yield
    finally:
        _public.reset(token)


def time_left(default):
    """Seconds this call may take. OutOfTime when nothing useful is left."""
    deadline = _deadline.get()
    if deadline is None:
        return default
    left = deadline - time.monotonic()
    if left < 1.5:
        raise OutOfTime("the time for this message is used up")
    return min(default, left)


def models(tier="simple"):
    """Ordered model names for this job, without providers that may not see it or have no key."""
    from .ai_client import provider_of, usable
    paid, small = os.getenv("NEXGEN_MODEL", "").strip(), os.getenv("NEXGEN_MODEL_SIMPLE", "").strip()
    if tier == "strong":
        names = _list("AI_MODELS_STRONG") or [paid, *FREE]
    else:
        names = _list("AI_MODELS_SIMPLE") or [small, *FREE, paid]
    out = []
    for name in names:
        if name and name not in out:
            provider = provider_of(name)
            if provider_allowed(provider) and usable(provider):
                out.append(name)
    return out


def tier_for(message):
    from .intent import complex_message
    return "strong" if complex_message(message) else "simple"


@lru_cache(maxsize=1)
def _price_table():
    table = json.loads((Path(__file__).parent / "model_prices.json").read_text(encoding="utf-8"))["prices"]
    try:
        table.update(json.loads(os.getenv("AI_PRICES", "{}")))
    except ValueError:
        pass
    return table


def cost(model, tokens_in, tokens_out):
    """US dollars, or 0 when the price of the model is not known."""
    price = _price_table().get(str(model))
    return (tokens_in * price[0] + tokens_out * price[1]) / 1_000_000 if price else 0.0
