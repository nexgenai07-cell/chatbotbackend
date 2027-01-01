# PATH: apps/ai/multi_agent/turn.py
"""What belongs to one chat turn only: the visitor's address, links shown once next to the answer, and whether the store changed."""
from contextvars import ContextVar

visitor_ip = ContextVar("ai_visitor_ip", default="")
_links = ContextVar("ai_turn_links", default=None)
_changed = ContextVar("ai_turn_changed", default=None)


def start(ip=""):
    visitor_ip.set(ip or "")
    _links.set([])
    _changed.set([])


def changed():
    """A tool changed something (cart, order, product ...): the open page loads its data again."""
    done = _changed.get()
    if done is not None:
        done.append(True)


def add_link(label, url):
    links = _links.get()
    if links is not None:
        links.append({"label": label, "url": url})


def metadata(existing=None):
    """`once` goes to the browser with the answer and is removed before the message is saved (chat_turns.commit)."""
    once = {}
    if _links.get():
        once["links"] = _links.get()
    if _changed.get():
        once["changed"] = True
    return {**(existing or {}), "once": once} if once else existing
