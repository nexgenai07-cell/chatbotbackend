# PATH: apps/ai/multi_agent/greetings.py
"""
Greetings and small talk for BOTH chats, in one place. Never needs a model.

The answer depends on what was said (salam is answered with wa alaikum assalam, hello with hello) and on the language of
the chat, so the same greeting always gets the same answer. "Hi, show me shoes" is a request, not a greeting.
"""
import re

from . import language

_HELLO = r"(?:h+i+|hi+ya|h+e+l+o+|h+e+y+a?|h+y+|good\s*(?:morning|evening|afternoon|day))"
_SALAM = (r"(?:(?:w[ao]?\W*)?a+l+[aeiy]*k+[uoa]*m*\W*(?:a*s+[aeiou]*l+a+m+)|"                      # wa alaikum assalam
          r"(?:a+s+[aeiou]*l+a+m+|s+a+l+a+m+)(?:\W*[oaeu]*\W*(?:wa?\W*)?a*l+[aeiy]*k+[uoa]*m*)?"      # assalam o alaikum
          r"(?:\W*wa?\W*rahmat\w*(?:\W*\w+){0,4})?|a\W?o\W?a)")
_SALAM_UR = r"(?:ا?ل?سلام(?:\s*و?\s*عل[یيى][کك]م)?(?:\s*ورحم\S*(?:\s*\S+){0,3})?)"      # Urdu and Arabic keyboards
_TAIL = r"(?:\W+(?:there|ji+|jee|g|sir|madam|bhai|dear|team|all|everyone|bot|assistant|yar|janab|بھائی|جی))*"
_GREET = re.compile(rf"^\W*(?:(?P<salam>{_SALAM}|{_SALAM_UR})|(?P<hello>{_HELLO}|ہیلو|ہائے))(?![\w'-]){_TAIL}", re.I)
# after "hi" without a comma only these words start a request; "Hello Kitty bag" stays one product name
_REQUEST = re.compile(r"^(i|we|you|can|could|do|does|is|are|what|which|where|when|how|who|show|find|add|remove|my|please|plz|"
                      r"mujhe|mje|mera|meri|mere|main|mein|kya|kia|koi|aap|ap|kaise|kese|create|delete|update|naya|nayi)\b", re.I)

_TALK = (
    ("how", r"(?:(?:and\s+)?how\s+(?:are|r)\s+(?:you|u)(?:\s+doing)?|(?:aap|ap|tum)?\s*(?:kaise|kese|kaisay|kesay)\s+(?:ho|hain|hen|h|hn)|"
            r"kya\s+hal+\s*(?:hai|h|he|chal)?|آپ\s+کیسے\s+ہیں|کیا\s+حال\s+ہے)"),
    ("who", r"(?:who\s+(?:are|r)\s+(?:you|u)|(?:tum|aap|ap)\s+(?:kon|kaun|koun)\s+(?:ho|hain|hen|h)|آپ\s+کون\s+ہیں)"),
    ("thanks", r"(?:(?:ok(?:ay)?\W+)?(?:many\s+)?(?:thanks?|thank\s*(?:you|u)|thx|shukri?y?a|shukria|jaz+ak\s*al+ah?)(?:\s+(?:so|very)\s+much|\s+a\s+lot|"
               r"\s+khair\w*)?|بہت\s+شکریہ|شکریہ)"),
    ("bye", r"(?:(?:good\s*)?bye(?:\s*bye)?|allah\s*hafi[sz]|khuda\s*hafi[sz]|see\s+you|اللہ\s+حافظ|خدا\s+حافظ)"),
)
_TALK = tuple((kind, re.compile(rf"^\W*{pattern}{_TAIL}\W*$", re.I)) for kind, pattern in _TALK)

_TEXT = {
    "shop": {
        "english": "I'm this store's assistant. Ask me about products, deals, your cart or your orders.",
        "roman": "Main is store ka assistant hoon. Products, deals, cart ya apne orders ke baare mein poochein.",
        "urdu": "میں اس اسٹور کا اسسٹنٹ ہوں۔ مصنوعات، ڈیلز، کارٹ یا اپنے آرڈرز کے بارے میں پوچھیں۔"},
    "admin": {
        "english": "What would you like to manage? I can show reports, orders and stock, and add or change products.",
        "roman": "Store mein kya manage karna hai? Reports, orders aur stock dikha sakta hoon, products add ya change bhi.",
        "urdu": "اسٹور میں کیا مینیج کرنا ہے؟ میں رپورٹس، آرڈرز اور اسٹاک دکھا سکتا ہوں، اور مصنوعات شامل یا تبدیل کر سکتا ہوں۔"},
    "how": {"english": "I'm fine, thank you! How can I help you with the store?",
            "roman": "Main theek hoon, shukriya! Store ke baare mein kya madad karoon?",
            "urdu": "میں ٹھیک ہوں، شکریہ! اسٹور کے بارے میں کیا مدد کروں؟"},
    "thanks": {"english": "You're welcome! Anything else?", "roman": "Khushi hui! Aur kuch chahiye to batayein.",
               "urdu": "خوشی ہوئی! اور کچھ چاہیے تو بتائیں۔"},
    "bye": {"english": "Goodbye! Come again.", "roman": "Allah hafiz! Dobara zaroor aayein.",
            "urdu": "اللہ حافظ! دوبارہ ضرور آئیں۔"},
}
_OPEN = {"salam": {"english": "Wa alaikum assalam!", "roman": "Wa alaikum assalam!", "urdu": "وعلیکم السلام!"},
         "hello": {"english": "Hello!", "roman": "Hello!", "urdu": "ہیلو!"}}


def split(text):
    """(kind, rest): kind is "salam", "hello" or None; rest is what follows the greeting."""
    text = str(text or "").strip()
    found = _GREET.match(text)
    if not found:
        return None, text
    kind, rest = ("salam" if found["salam"] else "hello"), text[found.end():]
    again = split(rest) if rest.strip() else (None, "")       # "hi, assalam o alaikum"
    if again[0]:
        return ("salam" if "salam" in (kind, again[0]) else "hello"), again[1]
    clean = re.sub(r"^[\W_]+", "", rest)
    if clean and kind == "hello" and not re.match(r"^\s*[,.!:;\n-]", rest) and not _REQUEST.match(clean):
        return None, text
    return kind, clean


def _read(text):
    """(greeting kind, small talk kind, rest), or None when the message is more than that."""
    kind, rest = split(text)
    talk = next((name for name, pattern in _TALK if pattern.match(rest)), None) if rest else None
    return None if (kind is None or rest) and not talk else (kind, talk, rest)


def is_greeting(text):
    return _read(text) is not None


def reply(text, session_key="", admin=False):
    """The ready answer, or None when the message is more than a greeting."""
    found = _read(text)
    if found is None:
        return None
    kind, talk, rest = found
    code = language.known(session_key) or language.guess(text if kind is None else rest)
    if language.guess(text) == "urdu":
        code = "urdu"
    if code not in ("english", "roman", "urdu"):
        code = "roman" if kind == "salam" else "english"
    language.suggest(code, session_key)       # only when this chat has no language yet
    opening = f"{_OPEN[kind][code]} " if kind else ""
    body = _TEXT["admin" if admin else "shop"] if talk in (None, "who") else _TEXT[talk]
    return opening + body[code]


def without_greeting(text):
    """'Salam, shoes dikhao' -> 'shoes dikhao'. The message itself when nothing or only a greeting is left."""
    kind, rest = split(text)
    return rest if kind and rest else text
