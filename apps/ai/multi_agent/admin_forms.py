# PATH: apps/ai/multi_agent/admin_forms.py
"""
ADMIN: create, change and delete products and categories, and change stock, by talking.

A request to change something is a task, not a search: the missing details are asked for (all at once, answered in one
message or one by one), what was already said is remembered, a preview is shown, and "confirm" runs it through
admin_actions / direct_actions like every other change. No model is needed. Names, prices and numbers are taken from the
admin's own words, products and categories are looked up in the store, and authz.py checks the admin's scope.
"""
import logging
import re
from decimal import Decimal, InvalidOperation

from django.core.cache import cache

from .. import authz
from . import language
from .admin_actions import NEEDS_TOKEN
from .category_products import _all_rows
from .privacy import public_error
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 15 * 60
_STOP = re.compile(r"^\s*/?(cancel(\s+(kar|karo|kar\s*do))?|nahi|no|rehne\s*do|stop|chhoro|choro)\s*[.!]*\s*$", re.I)
_SKIP = re.compile(r"^\s*(skip|none|no\s+category|baghair|chhor\s*do|nothing)\W*$", re.I)
_PRODUCT = re.compile(r"\b(products?|prodcts?|items?)\b|پروڈکٹ|مصنوع", re.I)
_CATEGORY = re.compile(r"\bcategor\w*\b|\bcatagor\w*\b|کیٹیگری|کیٹگری", re.I)
_CREATE = re.compile(r"\b(create|add|new|naya|nya|nayi|nai|bana\w*|insert|launch|daal\w*|dal\s*do)\b|نیا|نئی|بنا|شامل", re.I)
_CHANGE = re.compile(r"\b(update|change|edit|modify|badal\w*|badl\w*|set|rename|correct|theek|kar\s*do|kardo|krdo|kr\s*do|karo|kro|kar\s*dein|karna|krna|"
                     r"increase|decrease|reduce|raise|barha\w*|kam|ghata\w*|restock|activate|deactivate|enable|disable|hide|unhide)\b|تبدیل|بدل", re.I)
_DELETE = re.compile(r"\b(delete|remove|hata\w*|uda\s*do|khatam\s+kar\w*)\b|حذف|ہٹا", re.I)
_STOCK = re.compile(r"\b(stock|inventory|restock)\b|اسٹاک", re.I)
_UP = re.compile(r"\b(add|increase|barha\w*|raise|more|plus|restock|daal\w*|aur|mazeed)\b", re.I)
_DOWN = re.compile(r"\b(reduce|decrease|kam|minus|ghata\w*|less|nikal\w*|remove)\b", re.I)
# questions, and subjects that have their own handlers
_ASKS = re.compile(r"\?|؟|\b(how|what|why|which|when|who|kaise|kese|kyun|kya|kitn\w*|kaun\w*|kon\w*|show|list|dikha\w*|batao|btao|find|search|view|"
                   r"report|sab\s+se)\b", re.I)
_OTHERS = re.compile(r"\b(discounts?|coupons?|campaigns?|sale|reviews?|orders?|returns?|refunds?|payments?|accounts?|posts?|instagram|facebook|"
                     r"whats\s*app|variants?|notifications?|customers?|complaints?|messages?|audit|store\s+(name|phone|address)|related)\b|\bORD-", re.I)

_FIELDS = (
    ("purchase_price", r"(?:purchase|cost|buying|khareed\w*)\s*(?:price|qeemat|rate)|cost|bought(?:\s+it)?(?:\s+(?:for|at))?"),
    ("price", r"(?:(?:selling|sale|retail|new)\s*)?(?:price|qeemat|rate)|sell(?:ing|s)?\s+(?:at|for)"),
    ("low_stock_threshold", r"low\s*stock\s*(?:threshold|limit|alert)"),
    ("sku", r"sku(?:\s*code)?"), ("stock", r"stock|quantity|qty|tadaad"), ("category", r"(?:in\s+)?category"),
    ("description", r"description|desc|tafseel"), ("name", r"(?:product\s+|category\s+)?(?:name|naam|title)|called|named"),
)
_LABEL = re.compile(r"(?<![\w-])(?:(?:ka|ki|ke|its|the|and|aur|with|new|naya|nayi)\s+)*(?:" +
                    "|".join(f"(?P<{name}>{words})" for name, words in _FIELDS) + r")(?![\w-])\s*(?:(?:is|hai|ko|to|=|:|-|of|ka|ki|ke|mein|me|se)(?=\W|\d|$)\s*)*",
                    re.I)
_NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(%|percent|fisad|k\b|hazar\b|hazaar\b|thousand\b)?", re.I)
_NUMERIC = ("price", "purchase_price", "stock", "low_stock_threshold")
_TRAIL = re.compile(r"(\s+(rakho|rakh\s*do|rakhna|kar\s*do|kardo|krdo|kr\s*do|kar\s*dein|karo|kro|kar|set|hai|hoga|please|plz|banao|bana\s*do|add|create|ho|do|"
                    r"mein|me|ko|ka|ki|ke|and|aur|with|wala|wali|naya|nayi|new|in|to|se))+\s*[.!]*\s*$", re.I)
_LEAD = re.compile(r"^\s*((please|plz|create|add|make|insert|launch|new|naya|nya|nayi|nai|bana\w*|aik|ek|one|a|an|the|product|item|category|do|mujhe|"
                   r"i\s+want\s+to|want\s+to|can\s+you|karna|karni|hai|h|karo|kar|named|called|name|naam|ka|ki|ke|jis|with|and|aur|for|store|mein|me|in|my|our|"
                   r"update|change|edit|delete|remove|hata\w*|rename|set|ko)\b\W*)+", re.I)

_TOOL = {("product", "create"): "create_product", ("product", "update"): "partial_update_product", ("product", "delete"): "delete_product",
         ("product", "stock"): "adjust_product_stock", ("category", "create"): "create_category",
         ("category", "update"): "partial_update_category", ("category", "delete"): "delete_category"}


class _Ask(Exception):
    """Stops with a question: (text, chips, the field the next bare answer belongs to)."""

    def __init__(self, text, chips=(), asking=None):
        super().__init__(text)
        self.text, self.chips, self.asking, self.draft = text, list(chips), asking, None


# ------------------------------------------------------------------ reading the message
def _amount(text):
    """(number, unit) or None."""
    found = _NUMBER.search(text or "")
    if not found:
        return None
    try:
        number = Decimal(found[1].replace(",", ""))
    except InvalidOperation:
        return None
    unit = (found[2] or "").lower()
    return (number * 1000, "") if unit in ("k", "hazar", "hazaar", "thousand") else (number, "%" if unit else "")


def _plain(number):
    number = Decimal(str(number))
    return int(number) if number == number.to_integral() else float(number)


def _text(value, limit=200):
    value = re.sub(r"\s+", " ", str(value or "")).strip(" ,;|.-'\"“”:")
    return _TRAIL.sub("", value).strip(" ,;|.-'\"“”:")[:limit]


def _clean(field, value):
    if field in _NUMERIC:
        amount = _amount(value)
        if amount is None or amount[1] == "%":
            return None
        return _plain(amount[0]) if field in ("price", "purchase_price") else int(amount[0])
    if field == "sku":
        value = _text(value)              # no spaces: "EV ROSE" must be asked again, not cut to "EV"
        return value.upper() if re.fullmatch(r"[A-Za-z0-9][\w-]{1,24}", value) else None
    if field == "description":
        return re.sub(r"\s+", " ", value or "").strip(" ,;|:")[:2000] or None
    return _text(value) or None


def _labelled(text, noun="product"):
    """({field: value}, text before the first label, {field: raw words})."""
    labels, found, raw = [], {}, {}
    for match in _LABEL.finditer(text):
        field = next(name for name, _ in _FIELDS if match.group(name))
        if noun == "category" and field not in ("name", "description"):
            continue
        if labels and labels[-1][0] == "description" and not re.search(r"[:=]\s*$", match.group(0)):
            continue                      # a word like "price" inside the description
        labels.append((field, match.start(), match.end()))
    for index, (field, _, end) in enumerate(labels):
        value = text[end:labels[index + 1][1] if index + 1 < len(labels) else len(text)]
        value = re.split(r"[|\n]", value)[0] if field != "description" else value.split("|")[0]
        if field in ("name", "category"):
            value = re.split(r",(?!\d)|;", value)[0]
        clean = _clean(field, value)
        if clean in (None, "") and field in _NUMERIC:          # "2500 price", "10 stock"
            before = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:rs|pcs|pieces|ka|ki|ke)?\s*$", text[:labels[index][1]], re.I)
            clean = _clean(field, before[1]) if before else None
        if clean not in (None, "") and field not in found:
            found[field], raw[field] = clean, value
    return found, (text[:labels[0][1]] if labels else text), raw


def _subject_name(head):
    quoted = re.search(r"[\"“'](.{2,120}?)[\"”']", head)
    name = _text(quoted[1] if quoted else _LEAD.sub("", re.split(r"[|\n]|,(?!\d)", head)[0]))
    return name if name and not _LEAD.fullmatch(name + " ") and not _NUMBER.fullmatch(name) else ""


def _start(text):
    """(noun, verb) when this message asks for such a change."""
    if _ASKS.search(re.split(r"[:\n]", text)[0]) or _OTHERS.search(text):
        return None
    category, product, stock = _CATEGORY.search(text), _PRODUCT.search(text), _STOCK.search(text)
    if stock and not (_CREATE.search(text) and re.search(r"\b(new|naya|nya|create|bana\w*)\b", text, re.I)) and (
            _UP.search(text) or _CHANGE.search(text) or _DOWN.search(text)):
        return "product", "stock"
    # "category" is only the subject when no product is named: "add product X, category Shoes"
    noun = "category" if category and not (product and product.start() < category.start()) and not re.search(
        r"\bin\s+categor|categor\w*\s+mein", text, re.I) else "product" if product else None
    field = re.search(r"\b(price|qeemat|rate|sku|name|naam|description|cost)\b", text, re.I)
    if noun and re.search(r"\b(new|naya|nya|nayi|nai|create|bana\w*)\b|نیا|نئی|بنا", text, re.I):
        return noun, "create"
    if noun and _DELETE.search(text):
        return noun, "delete"
    if noun and _CREATE.search(text) and not (field and _CHANGE.search(text) and re.search(r"\b(product|category)\s*#?\d", text, re.I)):
        return noun, "create"
    if noun and _CHANGE.search(text):
        return noun, "update"
    if field and _CHANGE.search(text) and not noun:
        return "product?", "update"       # "Rose Mist ki price 2500 kar do": only if that product exists
    if not noun and _DELETE.search(text):
        return "product?", "delete"
    if not noun and re.search(r"\b(update|edit|modify|change|badal\w*|badl\w*)\b", text, re.I):
        return "product?", "update"
    return None


# ------------------------------------------------------------------ looking things up
def _rows(noun, user):
    key = f"multi_agent:admin_{noun}:{user.id}"
    rows = cache.get(key)
    if rows is None:
        found = _all_rows("list_products" if noun == "product" else "list_categories", user)
        rows = [{"id": r["id"], "name": str(r.get("name") or ""), "sku": str(r.get("sku") or "")} for r in found if r.get("id")]
        cache.set(key, rows, 60)
    return rows


def _words(text):
    return re.findall(r"[^\W_]+", str(text).lower())


def _lookup(noun, text, user, say, required=True):
    """The product or category this text names."""
    rows = _rows(noun, user)
    number = re.search(rf"(?:\b{noun}s?\s*(?:id|number|no)?|\bid|#)\s*[:#]?\s*(\d+)\b", text, re.I)
    if number:
        row = next((r for r in rows if r["id"] == int(number[1])), None)
        if row:
            return row
        raise _Ask(say(f"There is no {noun} number {number[1]}. Write its name.", f"{noun} number {number[1]} nahi mila. Us ka naam likhein."),
                   ["cancel"], "target")
    low = " ".join(_words(text))
    named = [r for r in rows if r["name"] and re.search(rf"(?<!\w){re.escape(' '.join(_words(r['name'])))}(?!\w)", low)]
    named = named or [r for r in rows if r["sku"] and re.search(rf"(?<![\w-]){re.escape(r['sku'].lower())}(?![\w-])", text.lower())]
    if named:
        longest = max(len(r["name"]) for r in named)
        named = [r for r in named if len(r["name"]) == longest]
    else:
        said = {w for w in _words(_subject_name(_labelled(text, noun)[1])) if not w.isdigit()}
        named = [r for r in rows if said and said <= set(_words(r["name"]))]
    if len(named) == 1:
        return named[0]
    if named:
        shown = "\n".join(f"- {r['name']} ({noun} {r['id']})" for r in named[:8])
        raise _Ask(say(f"Which one?\n{shown}", f"Kaunsa wala?\n{shown}"), [f"{noun} {r['id']}" for r in named[:4]] + ["cancel"], "target")
    if not required:
        return None
    raise _Ask(say(f"Which {noun}? Write its name or number.", f"Kaunsa {noun}? Us ka naam ya number likhein."),
               (["cancel"] if noun == "product" else [r["name"] for r in rows[:5]] + ["cancel"]), "target")


def _category(value, user, say):
    """The category the admin named, by id."""
    rows = _rows("category", user)
    low = " ".join(_words(value))
    row = next((r for r in rows if " ".join(_words(r["name"])) == low), None) or next(
        (r for r in rows if low and (low.rstrip("s") == " ".join(_words(r["name"])).rstrip("s"))), None)
    if row:
        return row
    names = ", ".join(r["name"] for r in rows[:15]) or "-"
    raise _Ask(say(f"There is no category '{value}'. Choose one: {names}. Or write 'skip'.",
                   f"Category '{value}' nahi mili. In mein se chunein: {names}. Ya 'skip' likhein."),
               [r["name"] for r in rows[:5]] + ["skip", "cancel"], "category")


# ------------------------------------------------------------------ the forms
def _names(say):
    return {"name": say("name", "naam"), "price": say("selling price", "price (bechne ki)"),
            "purchase_price": say("purchase price (what it costs you)", "purchase price (aap ko kitne ka para)"),
            "sku": say("SKU, a unique code like SHOE-101", "SKU, aik unique code jaise SHOE-101"), "category": "category", "stock": "stock",
            "description": "description", "low_stock_threshold": say("low stock limit", "low stock limit")}


def _sku_idea(name):
    words = re.findall(r"[A-Za-z0-9]+", name or "")
    idea = "-".join(w.upper()[:8] for w in words[:3])[:25].strip("-")
    return idea if len(idea) >= 3 else ""


def _create_product(draft, user, say):
    data, names = draft["data"], _names(say)
    if data.get("name") and any(" ".join(_words(r["name"])) == " ".join(_words(data["name"])) for r in _rows("product", user)):
        name = data.pop("name")
        raise _Ask(say(f"A product named '{name}' already exists. Write another name.", f"'{name}' naam ka product pehle se hai. Doosra naam likhein."),
                   ["cancel"], "name")
    if data.get("sku"):
        # the same rules as the product form, checked now instead of after "confirm"
        try:
            answer = run_tool("check_product_sku", {"sku": data["sku"]}, user=user).get("data") or {}
        except ToolError as exc:
            raise _Ask(f"SKU: {public_error(exc)}", ["cancel"], data.pop("sku") and "sku") from exc
        answer = answer.get("data") if isinstance(answer.get("data"), dict) else answer
        if answer.get("available") is False or answer.get("exists") is True:
            taken = data.pop("sku")
            raise _Ask(say(f"SKU '{taken}' is already used or not valid. Write another one.", f"SKU '{taken}' pehle se hai ya theek nahi. Doosra likhein."),
                       ["cancel"], "sku")
    for field in ("price", "purchase_price"):
        if field in data and not 0 < data[field] < 100000000:
            data.pop(field)
            raise _Ask(say(f"The {names[field]} must be more than 0.", f"{names[field]} 0 se zyada honi chahiye."), ["cancel"], field)
    missing = [f for f in ("name", "price", "purchase_price", "sku") if data.get(f) in (None, "")]
    if missing:
        idea = _sku_idea(data.get("name")) if missing == ["sku"] else ""
        chips = ([f"SKU {idea}"] if idea else []) + ["cancel"]
        if len(missing) == 1:
            raise _Ask(say(f"What is the {names[missing[0]]}?", f"{names[missing[0]]} kya hai?"), chips, missing[0])
        listed = "\n".join(f"- {names[f]}" for f in missing)
        known = ", ".join(f"{names[f].split(' (')[0].split(',')[0]}: {data[f]}" for f in ("name", "price", "purchase_price", "sku") if data.get(f))
        head = say("For the new product please send:", "Naye product ke liye ye bhej dein:")
        example = say("In one message, like 'name: Blue Mug, price: 500, purchase price: 300, SKU: MUG-01', or one by one. You can also add stock, "
                      "category, a description and a photo.",
                      "Aik message mein, jaise 'name: Blue Mug, price: 500, purchase price: 300, SKU: MUG-01', ya aik aik kar ke. Stock, "
                      "category, description aur photo bhi de sakte hain.")
        if known:
            raise _Ask(say(f"Noted: {known}\n\nStill needed:\n{listed}", f"Note kar liya: {known}\n\nAbhi ye baqi hai:\n{listed}"), chips, missing[0])
        raise _Ask(f"{head}\n{listed}\n\n{example}", chips, missing[0])
    if "category" not in data:
        rows = _rows("category", user)
        if rows:
            raise _Ask(say("Which category? Or write 'skip'.", "Kaunsi category? Ya 'skip' likhein."), [r["name"] for r in rows[:6]] + ["skip", "cancel"],
                       "category")
        data["category"] = None
    row = _category(data["category"], user, say) if data["category"] else None

    body = {"name": data["name"], "price": data["price"], "purchase_price": data["purchase_price"], "sku": data["sku"]}
    if row:
        body["category_id"] = row["id"]
    for source, target in (("stock", "total_stock"), ("description", "description"), ("low_stock_threshold", "low_stock_threshold")):
        if data.get(source) not in (None, ""):
            body[target] = data[source]
    lines = [say("This product will be created:", "Ye product banega:"), f"- {names['name']}: {data['name']}", f"- price: Rs {data['price']}",
             f"- purchase price: Rs {data['purchase_price']}", f"- SKU: {data['sku']}", f"- category: {row['name'] if row else '-'}",
             f"- stock: {data.get('stock') or 0}"]
    if data.get("description"):
        lines.append(f"- description: {data['description'][:200]}")
    lines.append(f"- photo: {say('attached', 'sath hai') if draft.get('file_id') else say('none (attach one here to add it)', 'nahi (yahan attach kar ke de sakte hain)')}")
    if data["purchase_price"] >= data["price"]:
        lines.append(say("WARNING: the purchase price is not below the selling price.", "WARNING: purchase price bechne ki price se kam nahi."))
    done = say(f"Product '{data['name']}' was created.", f"Product '{data['name']}' ban gaya.")
    if draft.get("file_id"):
        return {"method": "POST", "path": "products/", "body": None, "params": None, "data": {k: str(v) for k, v in body.items()},
                "file_id": draft["file_id"], "file_field": "images", "done": done, "summary": "\n".join(lines)}, lines
    return {"tool": "create_product", "args": {"data": body}, "done": done}, lines


def _new_amount(field, current, words, said):
    """'200 kam karo', '10% barhao' or simply the new amount."""
    amount = _amount(words)
    if amount is None:
        return None
    number, percent = amount[0], amount[1] == "%"
    down, up = _DOWN.search(said), re.search(r"\b(increase|barha\w*|raise|plus|zyada)\b", said, re.I)
    absolute = re.search(r"\b(to|=|:)\s*(rs\.?\s*)?\d", said, re.I) and not percent
    if (down or up or percent) and not absolute:
        if not (down or up):
            return None
        change = Decimal(str(current or 0)) * number / 100 if percent else number
        return _plain((Decimal(str(current or 0)) + (change if up else -change)).quantize(Decimal("0.01")))
    return _plain(number)


def _update_product(draft, user, say):
    names, row = _names(say), draft["target"]
    now = run_tool("get_product", {"product_id": row["id"]}, user=user).get("data") or {}
    now = now.get("data") if isinstance(now.get("data"), dict) else now
    data = draft["data"]
    if not data:
        field = next((m.lastgroup for m in _LABEL.finditer(draft.get("said", ""))), None)      # "Rose Mist ki price badlo"
        if field in names and field != "stock":
            short = names[field].split(" (")[0].split(",")[0]
            old = now.get(field) if field != "category" else now.get("category_name")
            old = f" ({say('now', 'abhi')}: {str(old)[:80]})" if old not in (None, "") else ""
            raise _Ask(say(f"What is the new {short} of '{row['name']}'{old}?", f"'{row['name']}' ki nayi {short} kya hai{old}?"), ["cancel"], field)
        raise _Ask(say(f"What should change on '{row['name']}'? For example 'price 2500', 'stock 40' or 'name: ...'.",
                       f"'{row['name']}' mein kya badalna hai? Jaise 'price 2500', 'stock 40' ya 'name: ...'."),
                   ["price", "stock", "name", "category", "description", "cancel"], "field")
    body, lines = {}, [say(f"Product '{row['name']}' (number {row['id']}) will change:", f"Product '{row['name']}' (number {row['id']}) mein ye badlega:")]
    for field, value in data.items():
        if field == "stock":
            continue
        if field == "category":
            found = _category(value, user, say)
            old = now.get("category")
            body["category_id"], value = found["id"], found["name"]
            old = old.get("name") if isinstance(old, dict) else now.get("category_name")
        else:
            if field in ("price", "purchase_price"):
                value = _new_amount(field, now.get(field), draft.get("raw", {}).get(field) or str(value), draft.get("said", ""))
                if value is None or value <= 0:
                    data.pop(field)
                    raise _Ask(say(f"What is the new {names[field]}?", f"Nayi {names[field]} kya hai?"), ["cancel"], field)
            body[field], old = value, now.get(field)
        shown = {True: say("on", "on"), False: say("off", "off")}.get(value, value) if isinstance(value, bool) else value
        label = say("visible in the shop", "shop mein nazar aana") if field == "is_active" else names[field].split(" (")[0].split(",")[0]
        lines.append(f"- {label}: {old if old not in (None, '') else '-'} -> {shown}"[:300])
    if "stock" in data:
        if body:
            lines.append(say("(Stock is changed separately; write it after this.)", "(Stock alag se badalta hai; is ke baad likhein.)"))
        else:
            return _stock(draft, user, say)
    return {"tool": "partial_update_product", "args": {"product_id": row["id"], "data": body},
            "done": say(f"Product '{row['name']}' was updated.", f"Product '{row['name']}' update ho gaya.")}, lines


def _stock(draft, user, say):
    row, said = draft["target"], draft.get("said", "")
    value = draft["data"].get("stock")
    if value is None:
        raise _Ask(say(f"How should the stock of '{row['name']}' change? For example 'add 20', 'reduce 5' or 'set to 40'.",
                       f"'{row['name']}' ka stock kaise badalna hai? Jaise '20 add karo', '5 kam karo' ya '40 kar do'."), ["cancel"], "stock")
    now = run_tool("get_product", {"product_id": row["id"]}, user=user).get("data") or {}
    now = now.get("data") if isinstance(now.get("data"), dict) else now
    total = now.get("total_stock")
    absolute = re.search(r"\b(set|to|=|:)\s*\d|\d+\s*(par\s+)?set\b", said, re.I)
    if _DOWN.search(said) and not absolute:
        delta = -value
    elif _UP.search(said) and not absolute:
        delta = value
    elif total is None:
        raise _Ask(say("Write how many to add or remove, like 'add 20'.", "Likhein kitna barhana ya kam karna hai, jaise '20 add karo'."), ["cancel"], "stock")
    else:
        delta = value - int(total)
    if not delta:
        draft["data"].pop("stock")
        raise _Ask(say(f"The stock is already {total}. Write another number.", f"Stock pehle hi {total} hai. Doosra number likhein."), ["cancel"], "stock")
    if total is not None and int(total) + delta < 0:
        draft["data"].pop("stock")
        raise _Ask(say(f"There are only {total} in stock.", f"Stock mein sirf {total} hain."), ["cancel"], "stock")
    lines = [say(f"Stock of '{row['name']}' (number {row['id']}):", f"'{row['name']}' (number {row['id']}) ka stock:"),
             (f"- {total} -> {int(total) + delta} ({delta:+d})" if total is not None else f"- {delta:+d}")]
    return {"tool": "adjust_product_stock", "args": {"product_id": row["id"], "delta": delta, "reason": "restock" if delta > 0 else "correction"},
            "done": say(f"The stock of '{row['name']}' was changed.", f"'{row['name']}' ka stock badal gaya.")}, lines


def _create_category(draft, user, say):
    data = draft["data"]
    if not data.get("name"):
        raise _Ask(say("What is the name of the new category?", "Nayi category ka naam kya hai?"), ["cancel"], "name")
    if any(" ".join(_words(r["name"])) == " ".join(_words(data["name"])) for r in _rows("category", user)):
        name = data.pop("name")
        raise _Ask(say(f"The category '{name}' already exists. Write another name.", f"Category '{name}' pehle se hai. Doosra naam likhein."), ["cancel"], "name")
    body = {k: data[k] for k in ("name", "description") if data.get(k)}
    lines = [say("This category will be created:", "Ye category banegi:")] + [f"- {k}: {v}" for k, v in body.items()]
    return {"tool": "create_category", "args": {"data": body}, "done": say(f"Category '{data['name']}' was created.", f"Category '{data['name']}' ban gayi.")}, lines


def _update_category(draft, user, say):
    row, data = draft["target"], {k: v for k, v in draft["data"].items() if k in ("name", "description", "is_active")}
    if not data:
        raise _Ask(say(f"What is the new name of the category '{row['name']}'?", f"Category '{row['name']}' ka naya naam kya hoga?"), ["cancel"], "name")
    lines = [say(f"Category '{row['name']}' will change:", f"Category '{row['name']}' mein ye badlega:")] + [
        f"- {k.replace('is_active', 'active')}: {v}" for k, v in data.items()]
    return {"tool": "partial_update_category", "args": {"category_id": row["id"], "data": data},
            "done": say(f"Category '{row['name']}' was updated.", f"Category '{row['name']}' update ho gayi.")}, lines


def _delete(draft, user, say):
    noun, row = draft["noun"], draft["target"]
    lines = [say(f"WARNING: the {noun} '{row['name']}' (number {row['id']}) will be DELETED.",
                 f"WARNING: {noun} '{row['name']}' (number {row['id']}) DELETE ho {'jayegi' if noun == 'category' else 'jayega'}.")]
    return {"tool": f"delete_{noun}", "args": {f"{noun}_id": row["id"]},
            "done": say(f"The {noun} '{row['name']}' was deleted.", f"{noun.title()} '{row['name']}' delete ho {'gayi' if noun == 'category' else 'gaya'}.")}, lines


_FORM = {("product", "create"): _create_product, ("product", "update"): _update_product, ("product", "stock"): _stock, ("product", "delete"): _delete,
         ("category", "create"): _create_category, ("category", "update"): _update_category, ("category", "delete"): _delete}


# ------------------------------------------------------------------ one message
def _new_draft(noun, verb, text, user, say):
    draft = {"noun": noun, "verb": verb, "data": {}, "said": text}
    found, head, raw = _labelled(text, noun)
    if verb == "create":
        if not found.get("name") and _subject_name(head):
            found["name"] = _subject_name(head)
        draft["data"] = found
        return draft
    renamed = re.search(r"\brename\s+(?:the\s+)?(?:product|category)?\s*(.+?)\s+(?:to|as)\s+(.+)$", text, re.I) or re.search(
        r"^(.+?)\s+(?:ka|ki)\s+(?:naam|name)\s+(?:badal\s*(?:kar|kr|ke)?|change\s*(?:kar\s*ke|karke)?)?\s*(.+)$", text, re.I)
    target_text = renamed[1] if renamed else head if verb != "stock" and head.strip() else text
    if renamed:
        found["name"] = _text(renamed[2])
    elif verb == "update" and "name" in found and not re.search(r"\b(name|naam)\b", text, re.I):
        found.pop("name")
    if verb == "stock":
        amount = _amount(re.sub(r"\b(product|id|#)\s*(id)?\s*[:#]?\s*\d+", " ", text, flags=re.I))
        found = {"stock": int(amount[0])} if amount else {}
    off = re.search(r"\b(deactivate|disable|hide|band|inactive)\b", text, re.I)
    on = re.search(r"\b(activate|enable|unhide|chalu|active)\b", text, re.I)
    if verb == "update" and (off or on) and not found:
        found["is_active"] = not off
    draft["data"], draft["raw"] = found, raw
    try:
        row = _lookup("product" if noun == "product?" else noun, target_text, user, say, required=False) or (
            _lookup("product", text, user, say, required=False) if noun != "category" and target_text != text else None)
    except _Ask as ask:
        draft["noun"] = "product" if noun == "product?" else noun
        ask.draft = draft
        raise
    if row and verb == "stock" and any(w.isdigit() for w in _words(row["name"])):
        # digits of the name are not a quantity
        rest = re.sub(re.escape(row["name"]), " ", text, flags=re.I)
        amount = _amount(re.sub(r"\b(product|id|#)\s*(id)?\s*[:#]?\s*\d+", " ", rest, flags=re.I))
        draft["data"] = {"stock": int(amount[0])} if amount else {}
    draft["target"] = row
    return draft


def _answer(draft, text, user, say):
    """Adds what this message says to the draft. False = it is about something else."""
    asking = draft.get("asking")
    if asking == "category" and _SKIP.match(text):
        draft["data"]["category"] = None
        return True
    if asking == "field":
        word = re.sub(r"\W+", " ", text).strip().lower()
        field = next((name for name, words in _FIELDS if re.fullmatch(words, word, re.I)), None)
        if field:
            draft["asking"] = field
            raise _Ask(say(f"What is the new {field.replace('_', ' ')}?", f"Naya {field.replace('_', ' ')} kya hai?"), ["cancel"], field)
    found, head, raw = _labelled(text, draft["noun"])
    if found:
        if asking and asking not in found and asking in ("name", "description") and _text(head) and not draft["data"].get(asking):
            found[asking] = _clean(asking, head)
        draft["data"].update({k: v for k, v in found.items() if v not in (None, "")})
        draft["raw"] = {**draft.get("raw", {}), **raw}
        draft["said"] = text if draft["verb"] in ("update", "stock") else draft.get("said", "")
        return True
    if draft.get("paused") or not asking:
        return False
    if asking == "target":
        draft["target"] = _lookup(draft["noun"], text, user, say)
        return True
    parts = [p for p in re.split(r"\n|,(?!\d{3}\b)", text) if p.strip()]
    missing = [f for f in ("name", "price", "purchase_price", "sku") if draft["data"].get(f) in (None, "")]
    if (draft["noun"], draft["verb"]) == ("product", "create") and len(parts) > 1 and len(parts) == len(missing):
        values = {field: _clean(field, part) for field, part in zip(missing, parts)}       # "Blue Mug, 500, 300, MUG-01"
        if all(v not in (None, "") for v in values.values()):
            draft["data"].update(values)
            return True
    value = _clean(asking, text)
    if value in (None, ""):
        if len(text.split()) > 6:
            return False
        names = _names(say)
        if asking == "sku":
            raise _Ask(say("A SKU has only letters, numbers and '-', without spaces, like SHOE-101.",
                           "SKU mein sirf letters, numbers aur '-' hote hain, bina space ke, jaise SHOE-101."), ["cancel"], asking)
        raise _Ask(say(f"I need the {names.get(asking, asking)}.", f"{names.get(asking, asking)} chahiye."), ["cancel"], asking)
    draft["data"][asking] = value
    draft["raw"] = {**draft.get("raw", {}), asking: text}
    draft["said"] = text if draft["verb"] in ("update", "stock") else draft.get("said", "")
    return True


def handle(message, user, session_key, trusted=True, file_id=None):
    """(text, None, chips) or None."""
    text = (message or "").strip()
    key = f"multi_agent:admin_form:{user.id}:{session_key}"
    draft = cache.get(key)

    def say(english, roman):
        return language.say(session_key, english, roman)

    def reply(answer, chips):
        if language.known(session_key) != "urdu":
            language.ready()
        return answer, None, chips

    try:
        begin = _start(text)
        if draft and _STOP.match(text):
            cache.delete_many([key] + [f"multi_agent:{name}:{user.id}:{session_key}" for name in ("admin", "direct")])
            return reply(say("Okay, nothing was changed.", "Theek hai, koi badlav nahi hua."), ["View sales report", "Check low stock"])
        # an answer such as "name: New Balance" or "add 20" is not a new request
        if draft and begin and not draft.get("paused") and (
                begin == (draft["noun"], draft["verb"]) and _labelled(text)[0] or draft.get("asking") == "stock" and begin[1] == "stock"
                or draft.get("asking") in ("name", "description") and begin[1] == "create" and not re.search(r"\b(product|category)\b", text, re.I)):
            begin = None
        if draft is None and begin is None:
            return None
        if begin:
            if not authz.tool_decision(_TOOL[("product" if begin[0] == "product?" else begin[0], begin[1])], user).allowed:
                cache.delete(key)
                return reply(say("Your admin account does not have permission to change products and categories.",
                                 "Aap ke admin account ko products aur categories badalne ki ijazat nahi."), [])
            if not trusted:
                return NEEDS_TOKEN, None, []
            draft = _new_draft(*begin, text, user, say)
            if draft["noun"] == "product?":
                if not draft["target"] and (_subject_name(_labelled(text)[1]) or not re.search(r"\b(price|qeemat|sku)\b", text, re.I)):
                    return None           # it names something that is not a product: another part may understand it
                draft["noun"] = "product"
        elif file_id and (draft["noun"], draft["verb"]) == ("product", "create"):
            _answer(draft, text, user, say) if _labelled(text)[0] else None
        elif _ASKS.search(re.split(r"[:\n]", text)[0]) or not _answer(draft, text, user, say):
            draft["paused"] = True        # another question first; "naya product banao" or a labelled detail goes on
            cache.set(key, draft, SECONDS)
            return None
        draft.pop("paused", None)
        if file_id:
            draft["file_id"] = str(file_id)
        if draft["verb"] != "create" and not draft.get("target"):
            draft["asking"] = "target"
            _lookup(draft["noun"], "", user, say)
        pending, lines = _FORM[(draft["noun"], draft["verb"])](draft, user, say)
    except _Ask as ask:
        draft = ask.draft or draft        # the first message can already need a choice ("which one?")
        if ask.asking == "target":
            draft["target"] = None
        draft["asking"] = ask.asking
        draft.pop("paused", None)
        cache.set(key, draft, SECONDS)
        for name in ("admin", "direct"):  # an older preview can not be confirmed any more
            cache.delete(f"multi_agent:{name}:{user.id}:{session_key}")
        return reply(ask.text, ask.chips)
    except ToolError as exc:
        logger.warning("[admin_forms] store data not available: %s", type(exc).__name__)
        return reply(say("The store did not answer: ", "Store se jawab nahi aaya: ") + public_error(exc), [])

    draft["asking"] = None
    cache.set(key, draft, SECONDS)        # "price 600" after the preview still changes this draft
    for name in ("admin", "direct"):
        cache.delete(f"multi_agent:{name}:{user.id}:{session_key}")
    cache.delete(f"multi_agent:admin_{draft['noun']}:{user.id}")
    cache.set(f"multi_agent:{'admin' if pending.get('tool') else 'direct'}:{user.id}:{session_key}", pending, 5 * 60)
    logger.info("[admin_forms] preview: %s %s", draft["verb"], draft["noun"])
    foot = say("Write 'confirm' to do it, or 'cancel'. You can still correct a detail.", "Karne ke liye 'confirm' likhein, warna 'cancel'. Koi cheez theek karni ho to likh dein.")
    return reply("\n".join(lines) + f"\n\n{foot}", ["confirm", "cancel"])


def finished(user, session_key):
    """The change was confirmed or cancelled: forget the draft."""
    cache.delete(f"multi_agent:admin_form:{user.id}:{session_key}")
