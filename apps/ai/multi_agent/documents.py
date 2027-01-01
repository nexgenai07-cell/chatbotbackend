# PATH: apps/ai/multi_agent/documents.py
"""Chat side of the document search: cache -> search -> checked answer. Same code for guests, customers and admins."""
import re

from . import observe, reply_cache
from .intent import classify
from .language import hint

_QUESTION = re.compile(r"\?|؟|\b(how|what|when|where|which|who|why|can|do|does|is|are|kya|kaise|kese|kab|kahan|kitn\w*|kyun|kaun\w*|"
                       r"kon\w*|batao|explain|tell)\b|کیا|کب|کیسے|کتن|کہاں", re.I)


def try_documents(message, user, history=None, session_key="", use_cache=True):
    """(text, sources) or None when the documents do not answer the question."""
    from ..rag.answer import answer
    # "confirm" or "show order ORD-1" is not a question for the documents, even when a word matches
    if classify(message) != "policy" and (classify(message) == "own_orders" or not _QUESTION.search(message)):
        return None
    code, reply_in, _ = hint(message, session_key)
    shared = use_cache and reply_cache.usable(message)
    if shared:
        saved = reply_cache.get(message, user, code)
        if saved:
            for item in saved[1]:
                observe.source(item["title"], item["section"], None)
            observe.event("cache", "hit")
            return saved
    found = answer(message, user, None if shared else history, reply_in)
    if found and shared:
        reply_cache.put(message, user, code, found)
    return found
