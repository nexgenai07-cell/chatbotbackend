# PATH: apps/ai/multi_agent/intent.py
"""
What the message is about (English, Roman Urdu, Urdu). Used for the trace, the model choice and the policy search.
It is never used to decide whether something is allowed: that is authz.py.
"""
import re

_CUSTOMER = (
    ("policy", r"^(?!.*\bORD-).*(\bhow\s+(do|can|to|does)\b.{0,15}|\b(kaise|kese)\b.{0,40}|\b(order|return|refund|payment|coupon)\b.{0,20}"
               r"\b(kaise|kese)\b.{0,20})\b(cancel|return|refund|pay|track|wapas|order|coupon|lagau?n)"),
    ("own_orders", r"\bORD-|\b(my|mer[aei]|mere)\b.{0,25}\b(orders?|parcel|returns?|complaints?|account)\b|\btrack\b|میرا آرڈر"),
    ("comparison", r"\bcompar|\bvs\b|versus|\bmuqabl|\bfarq\b|\bdifference\b|موازنہ"),
    ("policy", r"polic|\bfaq|\bhow\s+(long|much|many\s+days|do|can|to)\b.{0,40}(deliver|ship|return|refund|pay|cancel|order|contact)|"
               r"\b(kaise|kese|kitn[ei]\s+din|kab\s+tak)\b.{0,40}(deliver|return|refund|pay|cancel|order|wapas)|"
               r"\b(deliver\w*|return\w*|refund\w*|shipping|pay|payment|cancel\w*|wapas\w*)\b.{0,45}\b(kaise|kese|kitn[ei]\w*|kab|how|when|days?|din|"
               r"charges?|fees?|cost|time|methods?|options?|karta|karte|hota|hoti|hote|available)\b|"
               r"\b(cash\s+on\s+delivery|cod|warranty|guarantee|exchange|privacy|terms|contact|support\s+(number|email)|"
               r"opening\s+hours?|about\s+(us|the\s+store)|easypaisa|jazz\s*cash)\b|پالیسی|واپسی|ڈیلیوری"),
    ("recommendation", r"\bgifts?\b|tohfa|recommend|suggest|mashwara|\bbest\b|\bbudget\b|looking\s+for|something\s+for|"
                       r"\bwhat\s+should\s+i\b|kya\s+(lo+n|l[eu]n|khareed\w*)|\bk[aeiou]*\s+liye\b|\bneed\s+(a|an|some)\b|"
                       r"\bhelp\s+me\s+(choose|find|pick)\b|تحفہ|مشورہ"),
    ("cart_checkout", r"\bcart\b|check\s*out|\bbuy\b|khar[ie]*d|\bcoupon\b|wishlist"),
    ("deals", r"\bdeals?\b|\bsale\b|discount|offers?\b|trending|سیل"),
    ("price_stock", r"\bprices?\b|\bqeemat\b|kitn[ei]\s+(ka|ki|ke)|in\s+stock|available|\bstock\b|قیمت"),
    ("product_search", r"\b(show|find|search|dikha\w*|chahiye|products?|categor\w*)\b|چاہیے|دکھا"),
)
_ADMIN = (
    ("disclosure", r"whats\s*app.{0,30}(send|bhej)|(send|bhej\w*).{0,40}whats\s*app|\bexport\b|\bcsv\b|guest.{0,10}e-?mail"),
    ("payments", r"\bpayments?\b|\bqr\b|refund|easypaisa|jazz\s*cash"),
    ("reports", r"report|revenue|profit|sales|dashboard|summary|analytics|best\s*sell|growth|kamai|munafa"),
    ("inventory", r"stock|inventor|product|categor|variant|discount|coupon|campaign|\bsku\b"),
    ("orders", r"\borders?\b|\bORD-|\breturns?\b|\btrack"),
    ("customers", r"customers?|complaint|review|notif"),
    ("documents", r"polic|document|guide|how\s+(do|to)|kaise|kese|\bfaq"),
    ("store", r"audit|social|instagram|facebook|store|onboarding"),
)


def classify(message, channel="customer"):
    from .greetings import is_greeting, without_greeting
    text = str(message or "")
    if is_greeting(text):
        return "greeting"
    text = without_greeting(text)
    for name, pattern in (_ADMIN if channel == "admin" else _CUSTOMER):
        if re.search(pattern, text, re.I):
            return name
    return "other"


_HARD = re.compile(r"\bcompar|\bvs\b|difference|farq|because|kyun|\bwhy\b|recommend|suggest|budget|"
                   r"\b(and|aur)\b.{3,}\b(and|aur)\b|report|breakdown|trend|analy", re.I)


def complex_message(message):
    """True = worth the stronger model."""
    text = str(message or "")
    return len(text) > 160 or text.count("?") > 1 or bool(_HARD.search(text))
