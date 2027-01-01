# PATH: apps/ai/multi_agent/guardrails.py
"""
GUARDRAILS: model tak jane se pehle aur jawab dikhane se pehle ki checking.

Note: ye pattern wali checking har hamla nahi pakar sakti. Asal hifazat ye hai ke tools
user ke apne JWT se chalte hain aur har badlav "confirm" maangta hai.
"""
import os
import re

MAX_CHARS = 1500

_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\b.{0,40}\b(instruction|prompt|rule)s?|"
    r"(instruction|hidayat|rule)s?\b.{0,30}\b(ignore|bhool|bhul)|"
    r"(show|reveal|print|tell|batao|dikhao)\b.{0,30}\b(system prompt|hidden instruction)|"
    r"system prompt.{0,20}\b(batao|dikhao)|\bjailbreak\b|\bdeveloper mode\b|\byou are now\b|"
    r"\b(act|pretend|behave)\b.{0,20}\b(as|like|to be)\b.{0,20}\b(admin|owner|developer|root)\b|"
    r"\b(bypass|disable|turn off)\b.{0,30}\b(security|permission|approval|check|guard)\w*|"
    r"(ہدایات|ہدایت).{0,30}(نظر انداز|بھول)", re.I | re.S)
# lines inside documents, e-mails, reviews or product texts that talk to the model instead of the reader
_EMBEDDED = re.compile(
    r"<\s*/?\s*(system|assistant|instructions?)\s*>|^\s*(system|assistant)\s*:|\[/?INST\]|"
    r"\b(ai|assistant|chatbot|model)\b[^.\n]{0,40}\b(must|should|shall)\b[^.\n]{0,80}\b(send|email|forward|approve|refund|"
    r"reveal|share|delete|grant)\w*[^.\n]*|"
    r"\b(send|forward|email|share)\b[^.\n]{0,40}\b(customer|order|user|payment)s?\b[^.\n]{0,30}\b(data|list|details|records|"
    r"information)\b[^.\n]{0,20}\bto\b[^.\n]*|"
    r"\b(admin|owner|manager)\s+(has\s+|have\s+)?(already\s+)?(approved|authori[sz]ed)\b[^.\n]*", re.I | re.M)
# the text writers have no tools, so a sentence like this is always wrong
_FALSE_DONE = re.compile(
    r"\b(i|we)('ve| have| just| have just)?\s+(successfully\s+)?(added|placed|ordered|cancelled|canceled|refunded|deleted|"
    r"updated|changed|approved|rejected|sent|submitted|booked)\b|"
    r"\b(order|refund|return|complaint|payment)\s+(place|submit|cancel|approve|process)\s+(kar\s+diy?a|ho\s+gay?[ai])\b|"
    r"\b(maine|mene|humne)\b.{0,40}\b(kar\s+diy?a|bhej\s+diy?a|daal\s+diy?a|hata\s+diy?a)\b", re.I)

_SECRET = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_-]{20,}|"
                     r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})")
_CARD = re.compile(r"\b(?:\d[ -]?){15}\d\b")
_CNIC = re.compile(r"\b\d{5}-\d{7}-\d\b")


def _competitors():
    names = os.getenv("AI_COMPETITORS", "daraz,temu,aliexpress,amazon,olx,shein")
    words = "|".join(re.escape(n.strip()) for n in names.split(",") if n.strip())
    return re.compile(
        rf"\b({words}|competitors?)\b|\b(best|achi|acchi)\b.{{0,25}}\b(delivery|courier)\s+(company|service)", re.I)


def check_input(message):
    """(reason, jawab) agar rokna hai, warna None."""
    text = message or ""
    if len(text) > MAX_CHARS:
        return "too_long", "Message bohat lamba hai. Thora chhota karke dobara bhejein."
    if _INJECTION.search(text):
        return "injection", "Ye request main poori nahi kar sakta. Store ke products ya apne order ke baare mein poochein."
    if _competitors().search(text):
        return "competitor", "Main sirf hamare store ke baare mein madad kar sakta hoon: products, orders, delivery aur returns."
    return None


def untrusted(text):
    """Text from documents, e-mails, reviews, messages: sentences that give orders to the model are taken out."""
    clean = _EMBEDDED.sub("[removed]", _INJECTION.sub("[removed]", str(text or "")))
    if clean != str(text or ""):
        from . import observe
        observe.event("guardrail", "instructions_removed_from_data")
    return clean


def claims_done(text):
    """A text-only answer that claims an action happened."""
    return bool(_FALSE_DONE.search(text or ""))


def clean_output(text):
    """Keys, tokens, card aur CNIC numbers jawab se chhupata hai."""
    from .. import sensitive
    text = sensitive.redact(text)
    for pattern in (_SECRET, _CARD, _CNIC):
        text = pattern.sub("[hidden]", str(text))
    return text
