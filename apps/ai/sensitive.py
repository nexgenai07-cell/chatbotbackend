# PATH: apps/ai/sensitive.py
"""
Finds sensitive data in a text by pattern and by looking real customer names up in the database.

  restricted   : keys, passwords, card and CNIC numbers. Never leaves the store, no approval can release it.
  confidential : contact details, addresses, bank details, order numbers, customer names, business figures.

Patterns can miss free text ("my cousin's shop near the park"). That is why disclosure.py also asks for approval
whenever the RECIPIENT is not a known customer, whatever the text says.
"""
import re

RESTRICTED, CONFIDENTIAL = "restricted", "confidential"

_PATTERNS = (
    ("secret_key", RESTRICTED, re.compile(
        r"\b(sk-[\w-]{16,}|sk_(live|test)_\w{10,}|gsk_\w{16,}|AIza[\w-]{20,}|AKIA[0-9A-Z]{16}|ghp_\w{20,}|"
        r"xox[bp]-[\w-]{10,}|whsec_\w{10,})|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{5,}|"
        r"\b(postgres(ql)?|redis|mysql|mongodb)(\+\w+)?://\S+:\S+@")),
    ("password", RESTRICTED, re.compile(
        r"\b(password|passwd|pwd|otp|api[ _-]?key|secret[ _-]?key)\b\s*(is|hai|[:=])\s*\S{4,}", re.I)),
    ("cnic", RESTRICTED, re.compile(r"\b\d{5}-\d{7}-\d\b")),
    ("email", CONFIDENTIAL, re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*\w")),
    ("phone", CONFIDENTIAL, re.compile(r"(?<!\d)(?:\+|00)?(?:92|0)[ -]?3\d{2}[ -]?\d{7}(?!\d)|(?<!\d)\+\d{10,14}(?!\d)")),
    ("bank_account", CONFIDENTIAL, re.compile(r"\b[A-Z]{2}\d{2}[ ]?[A-Z]{4}[ ]?(?:\d[ ]?){12,20}\b")),
    ("address", CONFIDENTIAL, re.compile(
        r"\b(house|flat|plot|street|gali|mohalla|makan)\b\s*(no\.?|number|#)?\s*[\w-]*\d|\b(shipping|delivery|home)\s+address\b",
        re.I)),
    ("order_number", CONFIDENTIAL, re.compile(r"\bORD-\d{4}-\d+\b", re.I)),
    ("business_figures", CONFIDENTIAL, re.compile(
        r"\b(revenue|profit|munafa|turnover|purchase\s+price|cost\s+price|total\s+sales)\b", re.I)),
)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
ORDER_NO = _PATTERNS[7][2]


def _is_card(digits):
    """Luhn check, so a long tracking number is not mistaken for a card."""
    total = 0
    for index, digit in enumerate(reversed([int(d) for d in digits])):
        digit = digit * 2 if index % 2 else digit
        total += digit - 9 if digit > 9 else digit
    return total % 10 == 0


def _has_card(text):
    return any(13 <= len(digits) <= 19 and _is_card(digits)
               for digits in (re.sub(r"\D", "", found) for found in _CARD.findall(text)))


def _customer_names(text):
    """Two or more following words that are exactly a customer's full name."""
    from apps.orders.models import Customer
    words = re.findall(r"[^\W\d_]{2,}", text.lower())[:200]
    pairs = {" ".join(words[i:i + n]) for n in (2, 3) for i in range(len(words) - n + 1)}
    if not pairs:
        return False
    from django.db.models.functions import Lower
    return Customer.objects.annotate(_low=Lower("name")).filter(_low__in=pairs).exists()


def detect(text, names=True):
    """{"secret_key": "restricted", "phone": "confidential", ...}"""
    text = str(text or "")
    found = {kind: level for kind, level, pattern in _PATTERNS if pattern.search(text)}
    if _has_card(text):
        found["card_number"] = RESTRICTED
    if names and _customer_names(text):
        found["customer_name"] = CONFIDENTIAL
    return found


def level(found):
    levels = set(found.values())
    return RESTRICTED if RESTRICTED in levels else CONFIDENTIAL if levels else ""


def redact(text):
    """Hides restricted data. Used on every reply before it is shown or stored."""
    text = str(text)
    for _, kind_level, pattern in _PATTERNS:
        if kind_level == RESTRICTED:
            text = pattern.sub("[hidden]", text)
    return _CARD.sub(lambda m: "[hidden]" if 13 <= len(re.sub(r"\D", "", m[0])) <= 19
                     and _is_card(re.sub(r"\D", "", m[0])) else m[0], text)
