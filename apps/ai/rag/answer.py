# PATH: apps/ai/rag/answer.py
"""
Question -> answer from the documents with its source.

  * Nothing found            -> None (the caller says plainly that the information is not available)
  * The model may use only the sections found. Every source number it cites and every figure it writes is checked
    here; if a check fails, the matching section itself is shown instead of the model's words.
  * No model available       -> the matching section is shown as it is written.
"""
import logging
import re

from .. import sensitive
from ..multi_agent import guardrails, loop, observe, prompts, router
from ..multi_agent.ai_client import client
from . import search as finder

logger = logging.getLogger("ai.rag")

_CITE = re.compile(r"\s*\[(\d+(?:\s*,\s*\d+)*)\]")


def _numbers(text):
    return set(re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d)", "", text)))


def _checked(text, hits, question):
    """(text without markers, used hits) or None when the answer can not be trusted."""
    cited = {int(n) for group in _CITE.findall(text) for n in re.findall(r"\d+", group)}
    if not cited or not cited <= set(range(1, len(hits) + 1)):
        return None
    clean = _CITE.sub("", text).strip()
    known = _numbers(" ".join(f"{h.title} {h.section} {h.text}" for h in hits) + " " + question)
    listed = re.sub(r"^\s*\d+[.)]\s", "", clean, flags=re.M)      # "1." of a list is not a fact
    if not _numbers(listed) <= known:
        logger.warning("[rag] figure in the answer is not in the documents")
        return None
    return clean, [hits[n - 1] for n in sorted(cited)]


def _ask(question, history, hits, language_hint):
    blocks = "\n\n".join(
        f"[{n}] {h.title} / {h.section or 'General'} (updated {h.updated})\n{guardrails.untrusted(h.text)}"
        for n, h in enumerate(hits, 1))
    messages = [{"role": "system", "content": f"{prompts.DOCUMENTS}{language_hint}\n\nDOCUMENT SECTIONS:\n{blocks}"}]
    messages += loop.history_messages(history, limit=6, max_chars=800)
    messages.append({"role": "user", "content": question})
    for model in router.models(router.tier_for(question)):
        try:
            reply = client.with_options(timeout=12).chat.completions.create(
                model=model, messages=messages, temperature=0.1, max_tokens=1500)
            text = (reply.choices[0].message.content or "").strip()
        except Exception as exc:
            logger.warning("[rag] model %s failed: %s", model, type(exc).__name__)
            continue
        if "NOT_IN_DOCUMENTS" in text:
            return "none"
        checked = _checked(text, hits, question)
        if checked:
            return checked
    return None


def _sources(hits):
    names = dict.fromkeys(f"{h.title}: {h.section}" if h.section else h.title for h in hits)
    return "\n\nSource: " + "; ".join(list(names)[:3])


def answer(question, user, history=None, language_hint="", limit=5):
    """(text, [sources]) or None when the documents do not answer the question."""
    hits = finder.search(question, user, limit)
    if not hits:
        observe.step("search", "documents", True, None, found=0)
        return None
    observe.step("search", "documents", True, None, found=len(hits))
    public = all(h.access_level == "public" for h in hits)
    if public and not router.models("strong"):
        # no provider may see private data: ask with the question alone, without account or history
        with router.public_text(question):
            result = _ask(question, None, hits, language_hint)
    else:
        result = _ask(question, history, hits, language_hint)
    if result == "none":
        return None
    if result is None:                         # no model, or its answer failed the checks
        result = guardrails.untrusted(hits[0].text), hits[:1]
    text, used = result
    for hit in used:
        observe.source(hit.title, hit.section, hit.id)
    return (sensitive.redact(text) + _sources(used),
            [{"title": h.title, "section": h.section, "updated": h.updated} for h in used])
