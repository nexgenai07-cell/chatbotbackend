# PATH: apps/ai/multi_agent/cart_manage.py
"""
The cart in the chat, for guests and customers, without a model: show it, change a quantity, remove a product, empty it.
(Adding is chat_cart.py, ordering is checkout.py.)

A product is only ever matched against the items that really are in this person's cart. A quantity change is done at once
(it is easy to undo); removing something asks for "confirm" first.
"""
import logging
import re

from django.core.cache import cache

from .cart_actions import _CANCEL, _CONFIRM, _item_label, _words
from .chat_cart import guest_cart_key
from .language import say as _say
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 5 * 60
_CART = re.compile(r"\b(cart|basket|trolley)\b|کارٹ", re.I)
_OTHER = re.compile(r"wishlist|coupon|check\s*-?\s*out|\borders?\b|\bORD-|review|address|profile|complaint|discount|\bhow\b|kaise|kese|"
                    r"\b(add|daal\w*|dal)\b(?!.*\bmore\b)|\bbuy\b|khar[ie]+d", re.I)
_VIEW = re.compile(r"^\W*((show|view|see|open|check|display|what'?s|what\s+is|whats)\b.*\b(cart|basket)\b|(my|meri|mera|apni)?\s*(cart|basket)\W*|"
                   r".*\b(cart|basket)\b.*\b(dikha\w*|dekh\w*|batao|btao|kya|kia|show|check|total|items?|kitn\w*)\b.*|"
                   r".*\b(kya|kia|what|total|items?|kitn\w*)\b.*\b(cart|basket)\b.*|.*کارٹ.*)$", re.I | re.S)
_REMOVE = re.compile(r"\b(remove|delete|hata\w*|nikal\w*|take\s+out|drop)\b|ہٹا|نکال", re.I)
_CLEAR = re.compile(r"\b(clear|empty|khali)\b|خالی", re.I)
_ALL = re.compile(r"\b(all|everything|sab|sabhi|saar[aie]|sar[ai]|poor[ai]|tamam)\b", re.I)
_MORE = re.compile(r"\b(increase|barha\w*|bara\s*do|ziyada|zyada|more|plus)\b", re.I)
_LESS = re.compile(r"\b(decrease|reduce|less|kam|minus|ghata\w*)\b", re.I)
_SET = re.compile(r"\b(quantity|qty|tadaad|change|update|set|make|kar\s*do|krdo|kardo|kr\s*do|karo|kro|kar\s*dein|badal\w*)\b", re.I)
_NUMBER = re.compile(r"\b(\d{1,3})\b")
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10, "aik": 1, "ek": 1, "teen": 3, "char": 4,
                 "chaar": 4, "paanch": 5, "panch": 5, "das": 10}
_FILLER = set(_words(
    """remove delete hata hatao hatado hataden hatana hatana nikal nikalo nikaldo nikalna take out drop from the my a an in of to it this that these
    those cart basket mein me mai main se ko ki ka ke wala wali do dein den kar kr karo kro krdo kardo krna karna karni krni hai h hain
    please plz item items product products quantity qty tadaad change update set make increase decrease reduce barha barhao barhado
    barhana ziyada zyada more less kam plus minus ghata ghatao one two three four five six ten aik ek teen char chaar paanch panch das
    piece pieces pcs only sirf bas mujhe mje mera meri mere i want need and aur bhi by ab isko isay ise usko is us ye yeh wo woh its"""))


def who(user):
    """(tool arguments that name the cart, user for the tool). A customer's cart follows the login, a guest's the cart key."""
    if user is not None and user.is_authenticated:
        return {}, user
    return {"session_key": guest_cart_key.get()}, None


def has_cart(user):
    if user is not None and user.is_authenticated:
        return getattr(user, "role", None) == "customer"
    return bool(guest_cart_key.get())


def load(user):
    extra, person = who(user)
    data = run_tool("get_cart", extra, user=person).get("data")
    return data if isinstance(data, dict) else {}


def summary(cart, session_key):
    """The items and totals as text."""
    lines = []
    for item in cart.get("items") or []:
        line = f"- {_item_label(item)} x {item.get('quantity')}: Rs {item.get('total_price')}"
        if item.get("is_available") is False:
            line += _say(session_key, " (not available)", " (available nahi)", " (دستیاب نہیں)")
        lines.append(line)
    lines += ["", f"Subtotal: Rs {cart.get('subtotal')}"]
    if float(cart.get("discount_amount") or 0) > 0:
        lines.append(f"Discount: Rs {cart.get('discount_amount')}")
        lines.append(_say(session_key, "After discount", "Discount ke baad", "رعایت کے بعد") + f": Rs {cart.get('total')}")
    return "\n".join(lines)


def _chips(cart, session_key):
    if not cart.get("items"):
        return ["Show deals", "Trending products"]
    return ["Checkout"] + [f"Remove {_item_label(i)} from cart" for i in cart["items"][:2] if len(_item_label(i)) <= 55]


def _quantity(text, label):
    """(mode, number): "to" 3, "by" +2 / -1, or (None, None). Digits of the product's own name are not a quantity."""
    rest = text.lower()
    for word in re.findall(r"[a-z0-9]+", label.lower()):
        if any(c.isdigit() for c in word):
            rest = re.sub(rf"\b{re.escape(word)}\b", " ", rest, count=1)
    found = _NUMBER.search(rest)
    number = int(found[1]) if found else next((n for w, n in _NUMBER_WORDS.items() if re.search(rf"\b{w}\b", rest)), None)
    more, less = _MORE.search(rest), _LESS.search(rest)
    if (more or less) and not (number is not None and re.search(r"\bto\s+\d", rest)):
        return "by", (number or 1) * (1 if more else -1)
    return ("to", number) if number is not None else (None, None)


def _find(text, items):
    """Items of the cart the message can mean: full name first, then any word of the name."""
    said = set(_words(text))
    named = [i for i in items if set(_words((i.get("product") or {}).get("name"))) <= said]
    if named:
        exact = [i for i in named if set(_words(_item_label(i))) <= said]
        return exact or named
    wanted = {w for w in said - _FILLER if not w.isdigit()}
    if not wanted:
        return None                       # no product said at all
    return [i for i in items if wanted & set(_words(_item_label(i)))]


def handle(message, user, session_key):
    """(text, products, suggestions) or None."""
    text = (message or "").strip()

    def say(english, roman, urdu=None):
        return _say(session_key, english, roman, urdu)

    key = f"multi_agent:cartedit:{getattr(user, 'id', None)}:{session_key}"
    pending = cache.get(key)
    if pending:
        cache.delete(key)
        if pending.get("tool") and _CONFIRM.match(text):
            return _run(pending["tool"], pending["args"], user, session_key, say, pending["label"])
        if _CANCEL.match(text):
            return say("Okay, nothing was changed.", "Theek hai, koi badlav nahi hua.", "ٹھیک ہے، کوئی تبدیلی نہیں ہوئی۔"), [], []
        if pending.get("ask") and len(text.split()) <= 8 and not _CART.search(text):
            text = f"{pending['ask']} {text}"         # "which one?" was asked: this names it

    about_cart = bool(_CART.search(text))
    change = _REMOVE.search(text) or _CLEAR.search(text) or _MORE.search(text) or _LESS.search(text) or _SET.search(text)
    if _OTHER.search(text) or not (about_cart or change):
        return None
    if not change and not _VIEW.match(text):
        return None
    if not has_cart(user):
        if not about_cart:
            return None
        return say("Open the cart icon at the top of the page to see your cart. Log in to manage it from this chat.",
                   "Apni cart dekhne ke liye upar cart icon kholein. Chat se cart sambhalne ke liye login karein.",
                   "اپنی کارٹ دیکھنے کے لیے اوپر کارٹ کا نشان کھولیں۔ چیٹ سے کارٹ سنبھالنے کے لیے لاگ ان کریں۔"), [], []
    try:
        cart = load(user)
    except ToolError as exc:
        logger.warning("[cart] not loaded: %s", type(exc).__name__)
        return (say("I could not load your cart right now. Please try again in a moment.",
                    "Cart abhi load nahi ho saki. Thori dair baad dobara koshish karein.",
                    "کارٹ ابھی لوڈ نہیں ہو سکی۔ تھوڑی دیر بعد دوبارہ کوشش کریں۔"), [], []) if about_cart else None
    items = cart.get("items") or []
    if not items:
        return (say("Your cart is empty. Tell me a product name and I will add it.",
                    "Aap ki cart khali hai. Product ka naam batayein, main add kar deta hoon.",
                    "آپ کی کارٹ خالی ہے۔ پروڈکٹ کا نام بتائیں، میں شامل کر دیتا ہوں۔"), [],
                ["Show deals", "Trending products"]) if about_cart else None
    if not change:
        return (say("Your cart:", "Aap ki cart:", "آپ کی کارٹ:") + "\n" + summary(cart, session_key), [], _chips(cart, session_key))

    ask = say("Write 'confirm' to do it, or 'cancel' to leave it.", "Karne ke liye 'confirm' likhein, chhorne ke liye 'cancel'.",
              "کرنے کے لیے 'confirm' لکھیں، چھوڑنے کے لیے 'cancel'۔")
    found = _find(text, items)
    if about_cart and not found and (_CLEAR.search(text) or (_REMOVE.search(text) and _ALL.search(text))):
        cache.set(key, {"tool": "clear_cart", "args": {}, "label": ""}, SECONDS)
        head = say(f"This removes everything from your cart ({len(items)} items).", f"Cart se sab kuch hat jayega ({len(items)} items).",
                   f"کارٹ سے سب کچھ ہٹ جائے گا ({len(items)} اشیاء)۔")
        return f"{head}\n{ask}", [], ["confirm", "cancel"]
    if found is None and len(items) == 1:
        found = items                     # "make it 3" with one product in the cart
    if not found:
        if found is None and (about_cart or re.search(r"quantity|qty", text, re.I)):
            found = items
        elif about_cart:
            return (say("That product is not in your cart.", "Ye product aap ki cart mein nahi hai.", "یہ پروڈکٹ آپ کی کارٹ میں نہیں ہے۔")
                    + "\n" + summary(cart, session_key), [], [])
        else:
            return None                   # about something else, not about the cart
    if len(found) > 1:
        cache.set(key, {"ask": text}, SECONDS)
        names = [_item_label(i) for i in found[:6]]
        return (say("Which one do you mean?", "Kaunsa wala?", "کون سا؟") + "\n" + "\n".join(f"- {n}" for n in names), [], names)

    item, label = found[0], _item_label(found[0])
    now = int(item.get("quantity") or 0)
    mode, number = _quantity(text, label)
    if _REMOVE.search(text) and not (_MORE.search(text) or _LESS.search(text)):
        wanted = now - number if number and number < now else 0
    elif mode == "by":
        wanted = now + number
    elif mode == "to":
        wanted = number
    else:
        cache.set(key, {"ask": f"{label} quantity"}, SECONDS)
        return say(f"How many {label} do you want? Now it is {now}.", f"{label} kitne chahiye? Abhi {now} hain.",
                   f"{label} کتنے چاہئیں؟ ابھی {now} ہیں۔"), [], []
    if wanted <= 0:
        cache.set(key, {"tool": "remove_cart_item", "args": {"item_id": item["id"]}, "label": label}, SECONDS)
        head = say(f"Remove from cart: {label} (quantity {now}).", f"Cart se hatega: {label} (quantity {now}).",
                   f"کارٹ سے ہٹے گا: {label} (تعداد {now})۔")
        return f"{head}\n{ask}", [], ["confirm", "cancel"]
    return _run("update_cart_item", {"item_id": item["id"], "quantity": min(wanted, 999)}, user, session_key, say, label)


def _run(tool, args, user, session_key, say, label):
    from .privacy import public_error
    extra, person = who(user)
    try:
        run_tool(tool, {**args, **extra}, user=person)
        cart = load(user)
    except ToolError as exc:
        logger.warning("[cart] %s failed: %s", tool, type(exc).__name__)
        head = say("That did not work", "Ye kaam nahi hua", "یہ کام نہیں ہوا")
        return f"{head}: {public_error(exc)}", [], ["Show my cart"]
    if tool == "clear_cart" or not cart.get("items"):
        return say("Done. Your cart is empty now.", "Ho gaya. Cart ab khali hai.", "ہو گیا۔ کارٹ اب خالی ہے۔"), [], ["Show deals"]
    done = (say(f"Removed: {label}.", f"Hata diya: {label}.", f"ہٹا دیا: {label}۔") if tool == "remove_cart_item" else
            say(f"Updated: {label}, quantity {args['quantity']}.", f"Update ho gaya: {label}, quantity {args['quantity']}.",
                f"اپڈیٹ ہو گیا: {label}، تعداد {args['quantity']}۔"))
    return f"{done}\n\n{summary(cart, session_key)}", [], _chips(cart, session_key)
