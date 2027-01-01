# PATH: apps/ai/multi_agent/reply_cache.py
"""
CACHE for answers from the store's documents (delivery, returns, payment methods ...).

Cached     : policy answers only. The key holds the document levels the reader may see, the language and the version
             number of the documents, so a change to any document makes the old answers unreachable at once.
Not cached : prices, stock, orders, recommendations (always read live) and any message with personal data.
             The cached answer is written without the chat history, so nothing private can end up in it.
AI_CACHE_SECONDS=0 turns it off.
"""
import hashlib
import os
import re

from django.core.cache import cache

from .. import authz, sensitive

# depends on the message before it
_CONTEXT = re.compile(r"\bis\s+(it|that|this|ka|ki|ke|ko|se|mein|me|par|pe)\b|\b(iska|iski|uska|uski|ye|yeh|wo|woh|it|that|this|them|ilawa|my|mera|meri|mere)\b|^\W*\w{1,4}\W*$", re.I)


def _seconds():
    try:
        return int(os.getenv("AI_CACHE_SECONDS", "3600"))
    except ValueError:
        return 3600


def _key(message, user, language):
    from ..rag import index
    text = " ".join(re.findall(r"\w+", message.lower()))
    raw = f"{index.version()}|{','.join(authz.document_levels(user))}|{language}|{text}"
    return "multi_agent:policy:" + hashlib.sha256(raw.encode()).hexdigest()


def usable(message):
    return bool(_seconds() > 0 and message and not _CONTEXT.search(message) and not sensitive.detect(message))


def get(message, user, language):
    try:
        return cache.get(_key(message, user, language))
    except Exception:
        return None


def put(message, user, language, answer):
    try:
        cache.set(_key(message, user, language), answer, _seconds())
    except Exception:
        pass
