# PATH: apps/ai/actions.py
"""
Confirm / Cancel buttons for changes the assistant prepared (frontend: PendingActionCard).

The chat already keeps one prepared change per admin and chat in the cache for five minutes and runs it when the
admin types "confirm". The buttons do exactly the same through the same code, so there is one place that executes.
A database row gives each prepared change an id, an owner, an expiry and a history.
"""
import hashlib
import json
import re
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone

from .models import AIActionRequest, ChatMessage
from .multi_agent.admin_actions import _CONFIRM, PENDING_SECONDS
from .multi_agent.privacy import action_label

_KEYS = ("direct", "admin")
_NOT_DONE = re.compile(r"^(Ye kaam nahi|Data nahi)", re.I)       # how admin_actions / direct_actions report a refusal


class ActionError(Exception):
    def __init__(self, code, message, status):
        super().__init__(message)
        self.code, self.status = code, status


def _pending(user_id, session_key):
    for name in _KEYS:
        found = cache.get(f"multi_agent:{name}:{user_id}:{session_key}")
        if found:
            return found
    return None


def _digest(pending):
    return hashlib.sha256(json.dumps(pending, sort_keys=True, default=str).encode()).hexdigest()


def _preview(pending, text):
    if not pending.get("tool"):
        text = pending.get("summary") or text
        lines = [line.strip("- ").strip() for line in text.split("\n") if line.strip()]
        return {"action": lines[0][:160] if lines else "change"}
    shown = {"action": action_label(pending["tool"])}
    for key, value in (pending.get("args") or {}).items():
        items = value.items() if isinstance(value, dict) else [(key, value)]
        shown.update({k: str(v)[:80] for k, v in items})
    return dict(list(shown.items())[:8])


def attach(user, session, user_text, reply_text, metadata):
    """Call after each admin turn: closes finished rows and adds the card for a newly prepared change."""
    pending = _pending(user.pk, session.session_key)
    digest = _digest(pending) if pending else None
    rows = AIActionRequest.objects.filter(kind="confirm", requested_by=user, session=session, status="pending")
    for row in rows.exclude(payload_hash=digest) if digest else rows:
        late = row.expires_at <= timezone.now()
        done = "failed" if _NOT_DONE.match(reply_text or "") else "executed"
        row.status = done if _CONFIRM.match(user_text or "") else "expired" if late else "cancelled"
        row.executed_at = timezone.now() if row.status == "executed" else None
        row.result = reply_text[:500] if row.status == "executed" else ""
        row.save(update_fields=["status", "executed_at", "result"])
    if not pending:
        return metadata
    row = rows.filter(payload_hash=digest).first() or AIActionRequest.objects.create(
        kind="confirm", requested_by=user, session=session,
        action=(pending.get("tool") or f"{pending.get('method')} {pending.get('path')}")[:120],
        payload={"stored": "cache"}, payload_hash=digest, preview=_preview(pending, reply_text),
        expires_at=timezone.now() + timedelta(seconds=PENDING_SECONDS))
    return {**(metadata or {}), "pending_action": {
        "action_id": str(row.id), "expires_at": row.expires_at.isoformat(), "preview": row.preview}}


def resolve(action_id, user, confirm):
    """
    The button was pressed. `user` is the logged-in admin from the request.
    Returns (row, [user message, AI message]).
    """
    from . import authz
    from .multi_agent.admin_reader import try_admin
    row = AIActionRequest.objects.select_related("session").filter(
        pk=action_id, kind="confirm", requested_by=user, session__is_deleted=False).first()
    if row is None:
        raise ActionError("NOT_FOUND", "Action not found.", 404)
    pending = _pending(user.pk, row.session.session_key)
    if row.status != "pending" or row.expires_at <= timezone.now() or not pending or _digest(pending) != row.payload_hash:
        AIActionRequest.objects.filter(pk=row.pk, status="pending").update(status="expired")
        raise ActionError("EXPIRED", "This confirmation has expired. Please repeat the request.", 410)
    # two quick clicks: only the first one continues
    if not AIActionRequest.objects.filter(pk=row.pk, status="pending").update(status="executing"):
        raise ActionError("EXPIRED", "This action was already handled.", 410)

    word = "confirm" if confirm else "cancel"
    token = authz.channel.set("admin")
    try:
        reply = try_admin(word, user=user, session_key=row.session.session_key, verified=True, trusted=True)
    except Exception:
        AIActionRequest.objects.filter(pk=row.pk).update(status="failed", result="error")
        raise
    finally:
        authz.channel.reset(token)
    text = reply[0] if reply else "This confirmation has expired. Please repeat the request."
    row.status = "cancelled" if not confirm else "expired" if not reply else "failed" if _NOT_DONE.match(text) else "executed"
    row.executed_at, row.result = timezone.now(), text[:500]
    row.save(update_fields=["status", "executed_at", "result"])
    # the "confirm" is saved as a user message too: chat_turns uses it to lock edit / retry of older messages
    said = ChatMessage.objects.create(session=row.session, sender="user", message=word)
    answered = ChatMessage.objects.create(session=row.session, sender="ai", message=text)
    return row, [said, answered]
