# PATH: apps/ai/rate_limiting.py
"""
WebSocket rate limiting (Requirement 11).

Sliding window made of two counters. The counters use cache.incr(), which is one atomic step in Redis, so many
messages sent at the same instant can not slip through together.
If the cache is down the message is refused (fail closed) and the reason is logged.
"""
import logging
import time

from django.core.cache import cache

logger = logging.getLogger(__name__)

MAX_MESSAGES = 5
WINDOW_SECONDS = 10
# many guests can share one address (office, mobile network), so the address gets a wider limit than one chat
MAX_PER_IP = 20


def _count(cache_key):
    cache.add(cache_key, 0, timeout=WINDOW_SECONDS * 3)
    try:
        return cache.incr(cache_key)
    except ValueError:              # expired between add() and incr()
        cache.set(cache_key, 1, timeout=WINDOW_SECONDS * 3)
        return 1


def check_rate_limit(key: str, limit: int = None) -> bool:
    """True = allowed, False = over the limit."""
    limit = MAX_MESSAGES if limit is None else limit
    try:
        now = time.time()
        window = int(now // WINDOW_SECONDS)
        passed = (now % WINDOW_SECONDS) / WINDOW_SECONDS
        current = _count(f"ws_rate_limit:{key}:{window}")
        previous = min(cache.get(f"ws_rate_limit:{key}:{window - 1}") or 0, limit)
        return current + previous * (1 - passed) <= limit
    except Exception:
        logger.exception("Rate limit cache check failed: refusing the message. Check CACHES / REDIS_URL.")
        return False


def check_all_rate_limits(session_key: str, user_id: int = None, ip: str = None) -> bool:
    """Per chat, per account and (guests) per address. All must pass."""
    if not check_rate_limit(f"session:{session_key}"):
        return False
    if user_id is not None and not check_rate_limit(f"user:{user_id}"):
        return False
    if user_id is None and ip is not None and not check_rate_limit(f"ip:{ip}", MAX_PER_IP):
        return False
    return True
