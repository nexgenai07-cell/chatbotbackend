# PATH: apps/ai/multi_agent/shop_assistant.py
"""
SALES ADVICE: "gift for my mother under 3000", "need shoes for running", "what should I buy".

Understands the need (budget by code, category by model and checked against the real list), asks ONE question when
too little is known, then recommends real products that are in stock, inside the budget. Products, prices and stock come
from the store API; the model only words the advice, and without a model the list is written by code.
"""
import json
import logging
import re

from django.core.cache import cache

from . import base, language, prompts, router
from .ai_client import client
from .catalog import _history, _image_of, _number, _prices_in, _slim, _write_answer, was_price
from .intent import classify
from .language import hint as language_hint
from .stock import in_stock
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 15 * 60
_NOT_HERE = re.compile(r"\bORD-|\b(return|refund|complain\w*|track|cancel|checkout|check\s*out|cart|wishlist|compare|policy)\b", re.I)
_ANYTHING = re.compile(r"\b(anything|any|kuch\s+bhi|koi\s+bhi|jo\s+bhi|not\s+sure|pata\s+nahi|you\s+(choose|decide)|aap\s+bata\w*)\b", re.I)
_AMOUNT = r"(?:rs\.?|pkr)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|hazar|hazaar|thousand|lakh)?\b"
_MAX = re.compile(rf"\b(?:under|below|less\s+than|up\s*to|upto|max(?:imum)?|within|budget(?:\s+(?:is|of|hai|mera))*)\s*:?\s*{_AMOUNT}|"
                  rf"{_AMOUNT}\s*(?:rs|rupees?|rupay\w*|pkr)?\s*(?:tak|se\s+(?:kam|neeche)|ke\s+(?:andar|under)|ka\s+budget|budget|or\s+less|max)", re.I)
_MIN = re.compile(rf"\b(?:above|over|more\s+than|at\s+least|min(?:imum)?)\s*:?\s*{_AMOUNT}|{_AMOUNT}\s*(?:se\s+(?:zyada|ziada|upar))", re.I)
_RANGE = re.compile(rf"{_AMOUNT}\s*(?:-|to|se)\s*{_AMOUNT}", re.I)
_FILLER = set("""i me my we want need looking for a an the some something anything please suggest recommend recommendation good
best nice gift gifts present tohfa budget under below within less than rs pkr rupees with to of in and or is are can you help find choose
pick buy what should show best mujhe mje mera meri mere ke ki ka liye koi kuch acha achi ache achha chahiye chahye hai hain h ho batao
btao dikhao do dein lena leni lun loon kya kia aap apni apne tak se kam mein me mai par wala wali le lo mother father wife husband sister
brother son daughter friend ammi abbu ami abu maa baap behan bhai biwi bv shohar dost beti beta kids child baby him her them it this that
birthday eid shadi wedding anniversary new nayi naya hazar thousand mashwara please plz bhi or aur""".split())


def _money(value, unit):
    number = _number(value)
    unit = (unit or "").lower()
    return None if number is None else number * (100000 if unit == "lakh" else 1000 if unit else 1)


def budget(text):
    """(min, max) in rupees; None when not said."""
    text = str(text or "")
    found = _RANGE.search(text)
    if found:
        low, high = _money(found[1], found[2] or found[4]), _money(found[3], found[4])
        if low is not None and high is not None and 0 < low < high and high >= 50:
            return low, high
    low = high = None
    found = _MAX.search(text)
    if found:
        high = _money(found[1] or found[3], found[2] or found[4])
    found = _MIN.search(text)
    if found:
        low = _money(found[1] or found[3], found[2] or found[4])
    return low, high


def _key(session_key):
    return f"multi_agent:advice:{session_key}"


def _categories():
    data = run_tool("list_categories", {}).get("data")
    rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    return [r for r in rows if isinstance(r, dict) and r.get("id") and r.get("name") and r.get("is_active", True)]


def _stem(word):
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _words(text):
    return [w for w in re.findall(r"[a-z][a-z-]+", str(text).lower()) if w not in _FILLER]


def _understand(text, categories):
    """(category ids, product words). The model may only choose from real categories."""
    said = {_stem(w) for w in _words(text)}
    named = [c["id"] for c in categories if {_stem(w) for w in _words(c["name"])} & said]
    if named:
        return named[:3], ""
    names = {c["name"].lower(): c["id"] for c in categories}
    messages = [{"role": "system", "content": prompts.NEED + ", ".join(c["name"] for c in categories[:80])},
                {"role": "user", "content": text[:400]}]
    for model in router.models("simple"):
        try:
            reply = client.with_options(timeout=8).chat.completions.create(
                model=model, messages=messages, temperature=0, max_tokens=300)
            raw = reply.choices[0].message.content or ""
            data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            ids = [names[str(n).lower()] for n in data.get("categories") or [] if str(n).lower() in names]
            words = " ".join(w for w in _words(data.get("words") or "") if w in str(text).lower())
            return ids[:3], words
        except Exception as exc:
            logger.warning("[advice] %s could not read the need: %s", model, type(exc).__name__)
    return [], " ".join(_words(text)[:4])


def _find(state):
    """In-stock products that fit, best first."""
    limits = {k: v for k, v in (("min_price", state.get("min")), ("max_price", state.get("max"))) if v}
    found = {}
    searches = [{"category_id": c} for c in state.get("categories") or []] or (
        [{"query": state["words"]}] if state.get("words") else [{}])
    for search in searches:
        data = run_tool("recommend_products", {**limits, **search, "limit": 24}).get("data")
        rows = data.get("results", []) if isinstance(data, dict) else (data or [])
        found.update({r["id"]: r for r in rows if isinstance(r, dict) and in_stock(r) is not False})

    def quality(row):
        sale = (_number(was_price(row) or 0) or 0) > (_number(row.get("final_price") or row.get("price")) or 0)
        return (-(_number(row.get("average_rating") or 0) or 0), -(_number(row.get("review_count") or 0) or 0), not sale,
                _number(row.get("final_price") or row.get("price")) or 0)
    return sorted(found.values(), key=quality)[:6]


def _price_of(row):
    return row.get("final_price") or row.get("price")


def _plain(rows, english):
    lines = []
    for row in rows:
        price, old = _price_of(row), was_price(row)
        line = f"- {row['name']}: Rs {price}"
        if old and (_number(old) or 0) > (_number(price) or 0):
            line += f" (was Rs {old})" if english else f" (pehle Rs {old})"
        if row.get("review_count"):
            line += f", {row.get('average_rating')}/5 ({row['review_count']} reviews)"
        lines.append(line)
    head = "These are in stock and fit what you asked for:" if english else "Ye products stock mein hain aur aap ki zaroorat ke mutabiq hain:"
    foot = ("Shall I compare two of them, or add one to your cart?" if english
            else "Kya in mein se do compare karun, ya koi cart mein add karun?")
    return f"{head}\n" + "\n".join(lines) + f"\n\n{foot}"


_SEARCH_WORDS = set("have has got sell show price stock available any all products product items item details about there".split())


def plain_search(text, english):
    """Product search without a model, for when no model is available. Real products or None."""
    words = [w for w in _words(text) if w not in _SEARCH_WORDS and not (w.isdigit() and any(budget(text)))][:5]
    if not words:
        return None
    try:
        data = run_tool("search_products", {"query": " ".join(words)}).get("data")
    except ToolError:
        return None
    rows = [r for r in (data.get("results", []) if isinstance(data, dict) else data or []) if isinstance(r, dict)]
    if not rows:
        return None
    low, high = budget(text)
    rows = [r for r in rows if (low is None or float(_price_of(r) or 0) >= low) and (high is None or float(_price_of(r) or 0) <= high)][:5]
    if not rows:
        return ("I found products like that, but none in that price range." if english else
                "Aisa product to hai, lekin is price mein nahi."), [], []
    lines = []
    for row in rows:
        stock = in_stock(row)
        note = "" if stock is not False else (" (out of stock)" if english else " (stock khatam)")
        lines.append(f"- {row['name']}: Rs {_price_of(row)}{note}")
    return "\n".join(lines), [_card(r) for r in rows], []


_QUICK_END = re.compile(r"\b(vs|versus|difference|farq|review\w*|rating\w*|best|better|why|kyun|how|kaise|kese|which|kaunsa|konsa|size\w*|"
                        r"colou?rs?|rang|variants?|detail\w*|tafseel|material|about|order\w*|history|discount|sale|deals?|coupon|new|latest|"
                        r"similar|like|jais[aei]|and|aur|or|ya|not|nahi|without|baghair)\b", re.I)


def _store_words():
    """Names of all products and categories, five minutes old at most. Only names: prices and stock are always read live."""
    from .category_products import _all_rows
    found = cache.get("multi_agent:store_words")
    if found is None:
        found = {"products": [r["name"] for r in _all_rows("list_products", None) if r.get("name")][:2000],
                 "categories": [(c["id"], c["name"]) for c in _categories()]}
        cache.set("multi_agent:store_words", found, 5 * 60)
    return found


def quick_search(text, session_key):
    """
    "show perfumes", "Rose Mist price", "shoes under 5000": when every word is the name of a product or category of this
    store there is nothing for a model to work out. Anything else returns None and goes to the agent.
    """
    text = text or ""
    if _QUICK_END.search(text) or len(text) > 120 or re.search(r"[^\x00-\x7F]", text):
        return None
    low, high = budget(text)
    words = [_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower())
             if w not in _FILLER and w not in _SEARCH_WORDS and w not in _QUICK_FILLER and not ((low or high) and re.fullmatch(r"\d+k?", w))]
    if not words or len(words) > 6:
        return None
    try:
        names = _store_words()

        def match(name):
            return set(words) <= {_stem(w) for w in re.findall(r"[a-z0-9]+", name.lower())}
        category = [c for c, name in names["categories"] if match(name)]
        if category:
            rows = _rows_of("recommend_products", {"category_id": category[0], "limit": 24})
        elif any(match(name) for name in names["products"]):
            rows = [r for r in _rows_of("search_products", {"query": " ".join(words)}) if match(str(r.get("name")))]
        else:
            return None
    except ToolError:
        return None
    if not rows:
        return None
    fits = [r for r in rows if (low is None or float(_price_of(r) or 0) >= low) and (high is None or float(_price_of(r) or 0) <= high)]
    note = ""
    if not fits:
        note = language.say(session_key, "Nothing in that price range. This is what we have:", "Is price mein kuch nahi. Ye available hai:",
                            "اس قیمت میں کچھ نہیں۔ یہ دستیاب ہے:") + "\n"
    rows, total = (fits or rows)[:6], len(fits or rows)
    lines = []
    for row in rows:
        old = was_price(row)
        line = f"- {row['name']}: Rs {_price_of(row)}"
        if old and (_number(old) or 0) > (_number(_price_of(row)) or 0):
            line += language.say(session_key, f" (was Rs {old})", f" (pehle Rs {old})", f" (پہلے Rs {old})")
        if in_stock(row) is False:
            line += language.say(session_key, " (out of stock)", " (stock khatam)", " (اسٹاک ختم)")
        lines.append(line)
    if total > len(rows):
        lines.append(language.say(session_key, f"There are {total - len(rows)} more. Tell me your budget to narrow it down.",
                                  f"{total - len(rows)} aur bhi hain. Budget batayein to behtar dikha sakta hoon.",
                                  f"{total - len(rows)} اور بھی ہیں۔ بجٹ بتائیں۔"))
    language.ready()
    in_hand = [r for r in rows if in_stock(r) is not False]
    chips = [f"Add {in_hand[0]['name']} to cart"] if in_hand else []
    if len(rows) > 1:
        chips.append(f"Compare {rows[0]['name']} and {rows[1]['name']}")
    return note + "\n".join(lines), [_card(r) for r in rows], [c for c in chips if len(c) <= 80]


_QUICK_FILLER = set("mil jayega jayegi jaega mile milega milegi sakta sakti rate cost costs qeemat kitne kitna kitni much how is es ap se ye yeh "
                    "dekhao dikha dikhaye dikhaen dikhain dekhna dekhni dekhne chahta chahti list mjhe view see your u ur store shop".split())


def _rows_of(tool, args):
    data = run_tool(tool, args).get("data")
    return [r for r in (data.get("results", []) if isinstance(data, dict) else data or []) if isinstance(r, dict) and r.get("name")]


def _card(row):
    category = row.get("category")
    return {"in_stock": in_stock(row), "product_id": row.get("id"),
            "category_id": category.get("id") if isinstance(category, dict) else category,
            "name": row.get("name"), "price": _price_of(row), "image": _image_of(row)}


def try_advice(user_message, chat_history=None, user=None, image=None, session_key=""):
    """(text, products, suggestions) or None."""
    text = user_message or ""
    key = _key(session_key)
    state = cache.get(key) or {}
    low, high = budget(text)
    follow_up = bool(state) and len(text.split()) <= 12 and not _NOT_HERE.search(text) and (
        state.get("asked") or low or high)
    if not base.enabled() or image or _NOT_HERE.search(text):
        return None
    if classify(text) != "recommendation" and not follow_up:
        return None
    try:
        code, reply_in, _ = language_hint(text, session_key)
        english = code == "english"
        if not follow_up:
            state = {"need": ""}
        state["need"] = f"{state.get('need', '')} {text}".strip()[-400:]
        state["min"], state["max"] = low or state.get("min"), high or state.get("max")
        categories = _categories()
        if not (follow_up and (low or high) and (state.get("categories") or state.get("words"))):
            ids, words = _understand(text, categories)
            state["categories"], state["words"] = ids or state.get("categories") or [], words or state.get("words", "")

        known = state["categories"] or state["words"]
        if not known and not state.get("asked") and not _ANYTHING.search(text):
            state["asked"] = True
            cache.set(key, state, SECONDS)
            names = [c["name"] for c in categories[:4]]
            if state["max"]:
                ask = ("Happy to help! What kind of product do you have in mind?" if english else
                       "Zaroor madad karta hoon! Kis qisam ka product chahiye?")
            else:
                ask = ("Happy to help! What kind of product is it for, and what is your budget?" if english else
                       "Zaroor madad karta hoon! Kis qisam ka product chahiye, aur budget kitna hai?")
            return ask, [], names

        rows = _find(state)
        note = ""
        if not rows and (state["min"] or state["max"]):
            rows = _find({**state, "min": None, "max": None})
            rows.sort(key=lambda r: _number(_price_of(r)) or 0)
            rows = rows[:3]
            note = ("Nothing in stock fits that budget. The closest options:" if english else
                    "Is budget mein abhi kuch stock mein nahi. Sab se qareeb ye hain:")
        state["asked"] = False
        cache.set(key, state, SECONDS)
        if not rows:
            return (("I found nothing in stock for that. Would you like to see the deals or the popular products?" if english
                     else "Is ke mutabiq abhi kuch stock mein nahi mila. Deals ya trending products dikhaun?"),
                    [], ["Show deals", "Trending products"])

        answer = None
        if not note:
            blocks = ["PRODUCTS IN STOCK: " + json.dumps(_slim(rows), ensure_ascii=False, default=str),
                      "WHAT THE CUSTOMER SAID: " + state["need"]]
            if user is not None and user.is_authenticated:
                from ..customer_context import get_customer_context
                blocks.append("EARLIER PURCHASES: " + get_customer_context(user))
            allowed = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", state["need"].replace(",", ""))}
            allowed.update(n for n in (state["min"], state["max"]) if n)
            allowed.update(_prices_in(rows))
            answer = _write_answer(text, _history(chat_history), blocks, reply_in, allowed, prompt=prompts.ADVISOR)
            # advice that names none of the real products is not usable
            if answer and not any(r["name"].lower() in answer.lower() for r in rows):
                answer = None
        named = [r for r in rows if answer and r["name"].lower() in answer.lower()]
        shown = (named or rows)[:3]
        answer = answer or (f"{note}\n" if note else "") + _plain(shown, english)
        chips = [f"Compare {shown[0]['name']} and {shown[1]['name']}"] if len(shown) > 1 else []
        return answer, [_card(r) for r in shown], [c for c in chips if len(c) <= 80] + [f"Add {shown[0]['name']} to cart"[:80]]
    except ToolError as exc:
        logger.warning("[advice] store data not available: %s", type(exc).__name__)
        return None
