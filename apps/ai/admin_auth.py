# PATH: apps/ai/admin_auth.py
"""
Who may open a chat session. Every REST view and both WebSocket consumers use this file.

  * A session that belongs to an account (customer or admin) opens only with that account's own login token.
    Knowing the session key is NOT enough.
  * An admin session also needs the account to still be an active admin.
  * A guest session has no account, so its long random session key is the only proof, exactly as before.

The check is always on. ADMIN_CHAT_STRICT=0 is honoured only with DEBUG=True (local work on an old frontend).
"""
import logging
import os

from django.conf import settings

logger = logging.getLogger("ai.admin_auth")

OK, LOGIN_REQUIRED, FORBIDDEN = "ok", "login_required", "forbidden"


def strict():
    return not (settings.DEBUG and os.getenv("ADMIN_CHAT_STRICT", "1").strip() == "0")


def is_admin_session(session):
    user = getattr(session, "user", None)
    return getattr(session, "channel", "") == "admin" or getattr(user, "role", None) == "admin"


def check(session, request_user, where=""):
    """OK / LOGIN_REQUIRED / FORBIDDEN. request_user comes from a verified token, never from the message."""
    if session.user_id is None:
        return FORBIDDEN if session.channel == "admin" else OK
    if request_user is None or not getattr(request_user, "is_authenticated", False):
        result = LOGIN_REQUIRED
    elif request_user.pk != session.user_id or not request_user.is_active:
        result = FORBIDDEN
    elif session.channel == "admin" and getattr(request_user, "role", None) != "admin":
        result = FORBIDDEN
    else:
        return OK
    logger.warning("[chat_auth] %s refused: %s (session id=%s)", where, result, session.pk)
    return result if strict() else OK


def can_access(session, request_user, where=""):
    return check(session, request_user, where) == OK
