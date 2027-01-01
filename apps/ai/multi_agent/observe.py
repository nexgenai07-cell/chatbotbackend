# PATH: apps/ai/multi_agent/observe.py
"""
OBSERVABILITY: one trace per chat message (route, models, tools, permission decisions, sources, tokens, cost, time).

Saved as a row in ai_traces and as a line in logs/ai_traces.jsonl.  Reports: python manage.py ai_report
Emails, phone numbers, keys and card numbers are masked before anything is written. Tool arguments are not logged.
"""
import contextvars
import json
import logging
import os
import re
import time
import uuid

from django.conf import settings

logger = logging.getLogger("ai.multi_agent")
_current = contextvars.ContextVar("ai_trace", default=None)
_last = contextvars.ContextVar("ai_trace_last", default=None)
_PRIVATE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\+?\d[\d -]{9,}\d")


def path():
    return settings.BASE_DIR / "logs" / "ai_traces.jsonl"


def mask(text):
    from .. import sensitive
    return _PRIVATE.sub("***", sensitive.redact(str(text or "")))


def start(message, user, session_key, channel="customer"):
    from .. import authz
    from . import intent
    trace = {"id": uuid.uuid4().hex[:12], "time": time.strftime("%Y-%m-%d %H:%M:%S"),
             "user": getattr(user, "id", None), "role": authz.role_of(user), "channel": channel,
             "session": str(session_key)[:8], "intent": intent.classify(message, channel),
             "message": mask(message)[:300], "steps": [], "decisions": [], "sources": [], "events": [],
             "tokens_in": 0, "tokens_out": 0, "cost": 0.0, "_start": time.monotonic(), "_key": session_key}
    _current.set(trace)
    return trace


def current():
    return _current.get()


def step(kind, name, ok=True, ms=None, **extra):
    trace = _current.get()
    if trace is not None:
        trace["steps"].append({"kind": kind, "name": str(name), "ok": ok, "ms": ms, **extra})


def decision(target, allowed, reason, role, scope=""):
    trace = _current.get()
    if trace is not None:
        trace["decisions"].append({"target": target, "allowed": allowed, "reason": reason, "role": role,
                                   "scope": scope})


def event(kind, name, **extra):
    trace = _current.get()
    if trace is not None:
        trace["events"].append({"kind": kind, "name": name, **extra})


def source(title, section, chunk_id):
    trace = _current.get()
    if trace is not None:
        trace["sources"].append({"title": title, "section": section, "chunk": chunk_id})


def model_down():
    """The AI models are the reason that nothing answered: every call of this turn failed, or no usable key is set."""
    from . import router
    if model_answered():
        return False
    trace = _current.get()
    tried = any(s["kind"] == "model" for s in (trace or {}).get("steps", []))
    return tried or not router.models("simple")


def model_answered():
    """False when every model call of this message failed (or none could be made)."""
    trace = _current.get() or {}
    return any(s["kind"] == "model" and s["ok"] for s in trace.get("steps", []))


def last_steps():
    """Steps of the message that was just finished (admin help text is written after the trace is closed)."""
    trace = _current.get() or _last.get() or {}
    return trace.get("steps", [])


def usage(model, tokens_in, tokens_out, cost):
    trace = _current.get()
    if trace is not None:
        trace["tokens_in"] += tokens_in
        trace["tokens_out"] += tokens_out
        trace["cost"] += cost


def _save_row(trace, key):
    from ..models import AITrace, ChatSession
    models = [s["name"] for s in trace["steps"] if s["kind"] == "model" and s["ok"]]
    AITrace.objects.create(
        trace_id=trace["id"], user_id=trace["user"], role=trace["role"], channel=trace["channel"],
        session=ChatSession.objects.filter(session_key=key).first() if key else None,
        intent=trace["intent"], route=trace["route"][:60], model=(models[-1] if models else "")[:80],
        message=trace["message"], reply=trace["reply"], steps=trace["steps"], sources=trace["sources"],
        decisions=trace["decisions"], events=trace["events"], cache_hit=any(e["kind"] == "cache" for e in trace["events"]),
        tokens_in=trace["tokens_in"], tokens_out=trace["tokens_out"], cost_usd=round(trace["cost"], 6),
        latency_ms=trace["ms"], error=trace["error"])


def route(name, reply="", error=""):
    """Which part answered. The last call wins."""
    trace = _current.get()
    if trace is not None:
        trace["_route"] = (name, reply, error)


def finish(trace):
    key = trace.pop("_key", "")
    route, reply, error = trace.pop("_route", ("none", "", ""))
    trace.update(route=route, reply=mask(reply)[:300], error=mask(error)[:300],
                 ms=int((time.monotonic() - trace.pop("_start")) * 1000))
    trace["cost"] = round(trace["cost"], 6)
    _current.set(None)
    _last.set(trace)
    logger.info("[ai_trace] id=%s route=%s ms=%s", trace["id"], route, trace["ms"])
    # a failed log must never stop the chat
    if os.getenv("AI_TRACE_DB", "1") != "0":
        try:
            _save_row(trace, key)
        except Exception:
            logger.exception("[ai_trace] row not saved")
    try:
        path().parent.mkdir(exist_ok=True)
        with open(path(), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(trace, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        logger.warning("[ai_trace] file not written: %s", exc)
