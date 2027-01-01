# PATH: apps/ai/multi_agent/checkout.py
"""
Ordering inside the chat, for guests and customers:

  "checkout" -> cart -> the details that are still missing (saved ones are used) -> full preview -> "confirm" -> order

No model takes part, so names, phone numbers and addresses are never sent to an AI provider, and nothing is ordered
without the preview and the customer's own "confirm". The order is made by the same checkout API as on the website
(same price, stock, coupon and rate limit checks). `expected_total` makes the API refuse when a price changed after the
preview, and the idempotency key makes a repeated "confirm" return the same order instead of a second one.

Paying stays outside the chat: card data is only ever typed on the checkout page, and the QR payment proof is uploaded
on the order page.
"""
import logging
import os
import re
import uuid
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from apps.orders.locations import canonical_province, provinces_for_city
from apps.orders.phone_utils import is_valid_local_phone, to_local_phone

from .. import authz
from . import base, cart_manage, turn
from .cart_actions import _CANCEL, _CONFIRM
from .language import say as _say
from .privacy import public_error
from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

SECONDS = 20 * 60
_CHECKOUT = re.compile(
    r"check[\s-]*out|\bplace\s+(my\s+|the\s+|an?\s+)?order\b|\bbuy\s+now\b|\bproceed\b|"
    r"\border\s+(karna|karni|kar\s*do|kardo|krna|krdo|kr\s*do|karo|place|book|dena|de\s*do)\b|چیک\s*آؤٹ|آرڈر\s+کر", re.I)
_OTHER_JOB = re.compile(r"cancel|return|refund|track|status|kahan|kidhar|history|complain|shikayat|\bORD-|last|pichl|dikha|show|"
                        r"\bhow\b|kaise|kese|why|kyun", re.I)
# clearly another question while the details are being collected
_ELSE = re.compile(r"\?|؟|\b(show|dikha\w*|cart|wishlist|track|cancel|compare|policy|return|refund|price|kitn\w*|kya|how|what|when|where|why|"
                   r"kaise|kese|kab|remove|add|delete|deals?|trending|search|find|help|english|urdu|want|need|have|looking|suggest|recommend|"
                   r"available|mujhe|batao|btao|(?:do|does|can|could|are|is)\s+(?:you|there|it|this))\b", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?92|0092|0)[\s-]?3\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_LABELS = (
    ("shipping_address", r"(?:shipping|delivery|home)?\s*(?:address|adress|pata)"), ("city", r"city|shehar|shehr"),
    ("province", r"province|sooba|suba"), ("postal_code", r"(?:postal|zip|post)\s*code|zip"), ("notes", r"notes?|instructions?"),
    ("name", r"(?:full\s*|my\s+)?name|naam"), ("email", r"e-?mail"), ("phone", r"phone|mobile|number|contact"),
)
_LABEL = re.compile(r"(?:^|[\n,;.]|\b(?:change|update|mera|meri|my|set|and|aur)\b)\s*(" +
                    "|".join(f"(?P<{name}>{words})" for name, words in _LABELS) +
                    r")\s*(?:is\b|hai\b|to\b|ko\b|[:=-])\s*", re.I)
_SHIPPING = {"standard": Decimal("299"), "express": Decimal("999")}
_FILL = re.compile(r"\b(shipping|delivery|please|plz|chahiye|kar\s*do|kardo|krdo|karo|wali|wala|with|method|the|use|go|se|hai)\b|[\W_]+", re.I)


def checkout_url():
    return str(getattr(settings, "FRONTEND_URL", "") or "").rstrip("/") + "/checkout"


def _site(path):
    return str(getattr(settings, "FRONTEND_URL", "") or "").rstrip("/") + path


def payment_methods():
    """What the chat may offer; the same as the checkout page, where card payment is switched off at the moment."""
    found = [m.strip().lower() for m in os.getenv("AI_CHECKOUT_PAYMENTS", "qr").split(",")]
    return [m for m in found if m in ("qr", "stripe")] or ["qr"]


def _key(user, session_key):
    return f"multi_agent:checkout:{getattr(user, 'id', None)}:{session_key}"


def is_open(user, session_key):
    return bool(cache.get(_key(user, session_key)))


# ------------------------------------------------------------------ reading the details
def _city(value):
    value = " ".join(re.sub(r"\b(city|shehar|mein|me|main|hai|h)\b", " ", value, flags=re.I).split()).strip(" .,")
    return value.title() if re.fullmatch(r"[A-Za-z][A-Za-z\s]{1,29}", value) else None


def _accept(field, value):
    """The clean value, or None."""
    value = " ".join(str(value or "").split()).strip(" ,;")
    if field == "shipping_address":
        return value[:500] if len(value) >= 8 and re.search(r"[^\W\d_]{2,}", value) else None
    if field == "city":
        return _city(value)
    if field == "province":
        return canonical_province(value.strip("."))
    if field == "postal_code":
        found = re.fullmatch(r"\D{0,3}(\d{4,6})\D{0,3}", value)
        return found[1] if found else None
    if field == "phone":
        phone = to_local_phone(value)
        return phone if is_valid_local_phone(phone) else None
    if field == "email":
        found = _EMAIL.search(value)
        try:
            validate_email(found.group(0) if found else "")
        except ValidationError:
            return None
        return found.group(0).lower()
    if field == "name":
        value = re.sub(r"^(mera\s+naam|my\s+name\s+is|i\s+am|main|naam|name)\s+|\s+(hai|hoon|hn|h)$", "", value, flags=re.I).strip(" .")
        return value[:100] if 2 <= len(value) and re.fullmatch(r"[^\W\d_][^\d_@:/]*", value) and len(value.split()) <= 6 else None
    if field == "notes":
        return value[:300] or None
    return None


def _choice(text, field):
    word = _FILL.sub("", text).lower()
    if field == "shipping_method":
        return {"standard": "standard", "normal": "standard", "299": "standard", "sasti": "standard", "1": "standard", "express": "express",
                "fast": "express", "jaldi": "express", "999": "express", "2": "express"}.get(word.replace("rs", ""))
    return {"qr": "qr", "easypaisa": "qr", "jazzcash": "qr", "qrpayment": "qr", "card": "stripe", "stripe": "stripe",
            "debitcard": "stripe", "creditcard": "stripe"}.get(word)


def _read(text, asking):
    """(details found in the message, what could not be used)."""
    found, wrong, rest = {}, None, text
    match = _EMAIL.search(rest)
    if match:
        value = _accept("email", match.group(0))
        if value:
            found["email"] = value
        rest = rest.replace(match.group(0), " , ")
    match = _PHONE.search(rest)
    if match:
        found["phone"] = _accept("phone", match.group(0))
        rest = rest.replace(match.group(0), " , ")
    labels = list(_LABEL.finditer(rest))
    for index, match in enumerate(labels):
        field = next(name for name, _ in _LABELS if match.group(name))
        value = rest[match.end():labels[index + 1].start() if index + 1 < len(labels) else len(rest)]
        clean = _accept(field, value)
        if clean:
            found[field] = clean
        elif field not in found and value.strip(" ,;.\n"):
            wrong = field
    if labels:
        head = rest[:labels[0].start()].strip(" ,;.\n")
        rest = head
    method = _choice(text, "shipping_method") or (
        "express" if re.search(r"\bexpress\b", text, re.I) else "standard" if re.search(r"\bstandard\b", text, re.I) else None)
    if method and (asking == "shipping_method" or not text.strip().isdigit()):
        found["shipping_method"] = method
        rest = "" if asking == "shipping_method" else rest
    if asking == "payment_method" and _choice(text, "payment_method"):
        found["payment_method"], rest = _choice(text, "payment_method"), ""

    rest = re.sub(r"(\s*,\s*)+", ", ", rest).strip(" ,;.\n")
    if asking and asking not in found and rest and asking not in ("shipping_method", "payment_method"):
        clean = _accept(asking, rest)
        if clean:
            found[asking] = clean
        else:
            wrong = wrong or asking
    if "shipping_address" in found and "city" not in found:          # "House 5, Gulberg, Lahore"
        parts = [p.strip() for p in re.split(r"[,\n]", found["shipping_address"]) if p.strip()]
        code = re.fullmatch(r"(.*?)[\s-]*(\d{5})", parts[-1]) if len(parts) > 1 else None
        if code and (not code[1] or provinces_for_city(code[1])):
            found.setdefault("postal_code", code[2])
            parts = parts[:-1] + ([code[1]] if code[1] else [])
        province = canonical_province(parts[-1]) if len(parts) > 2 else None
        if province and provinces_for_city(parts[-2]):
            found.setdefault("province", province)
            parts.pop()
        if len(parts) > 1 and provinces_for_city(parts[-1]):
            found["city"] = parts[-1].title()
            left = ", ".join(parts[:-1])
            found["shipping_address"] = left if len(left) >= 8 else found["shipping_address"]
    return {k: v for k, v in found.items() if v}, wrong


def _set_province(data):
    allowed = provinces_for_city(data.get("city") or "")
    if allowed and data.get("province") not in allowed:
        data.pop("province", None)
        if len(allowed) == 1:
            data["province"] = next(iter(allowed))
        elif "Islamabad Capital Territory" in allowed:
            data["province"] = "Islamabad Capital Territory"


def _missing(data, guest):
    fields = (["name", "email"] if guest else []) + ["phone", "shipping_address", "city", "province", "shipping_method"]
    if len(payment_methods()) > 1:
        fields.append("payment_method")
    return next((f for f in fields if not data.get(f)), None)


# ------------------------------------------------------------------ the conversation
def _question(field, say, data):
    if field == "name":
        return say("What is your full name?", "Aap ka poora naam kya hai?", "آپ کا پورا نام کیا ہے؟"), []
    if field == "email":
        return say("What is your email? The order link is sent there.", "Aap ki email kya hai? Order ka link wahin jayega.",
                   "آپ کی ای میل کیا ہے؟ آرڈر کا لنک وہیں جائے گا۔"), []
    if field == "phone":
        return say("What is your mobile number (03XXXXXXXXX)?", "Aap ka mobile number kya hai (03XXXXXXXXX)?",
                   "آپ کا موبائل نمبر کیا ہے (03XXXXXXXXX)؟"), []
    if field == "shipping_address":
        return say("What is the delivery address? House, street, area and city.",
                   "Delivery ka pata kya hai? Ghar, gali, ilaqa aur shehar.", "ڈیلیوری کا پتہ کیا ہے؟ گھر، گلی، علاقہ اور شہر۔"), []
    if field == "city":
        return say("Which city?", "Kaunsa shehar?", "کون سا شہر؟"), ["Karachi", "Lahore", "Islamabad"]
    if field == "province":
        options = sorted(provinces_for_city(data.get("city") or "") or ["Punjab", "Sindh", "Khyber Pakhtunkhwa", "Balochistan"])
        return say(f"Which province is {data.get('city')} in?", f"{data.get('city')} kis province mein hai?",
                   f"{data.get('city')} کس صوبے میں ہے؟"), options
    if field == "shipping_method":
        return say("Which delivery? Standard (Rs 299) or Express (Rs 999).", "Delivery kaunsi? Standard (Rs 299) ya Express (Rs 999).",
                   "ڈیلیوری کون سی؟ Standard (Rs 299) یا Express (Rs 999)۔"), ["Standard", "Express"]
    return say("How will you pay? QR (Easypaisa, JazzCash, bank) or Card.", "Payment kaise karenge? QR (Easypaisa, JazzCash, bank) ya Card.",
               "ادائیگی کیسے کریں گے؟ QR یا Card۔"), ["QR", "Card"]


def _problem(field, say):
    return {
        "phone": say("That is not a valid mobile number.", "Ye mobile number theek nahi.", "یہ موبائل نمبر درست نہیں۔"),
        "email": say("That is not a valid email address.", "Ye email theek nahi.", "یہ ای میل درست نہیں۔"),
        "shipping_address": say("Please write the full address.", "Poora pata likhein.", "پورا پتہ لکھیں۔"),
        "city": say("Please write only the city name, in English letters.", "Sirf shehar ka naam likhein, English letters mein.",
                    "صرف شہر کا نام انگریزی حروف میں لکھیں۔"),
        "province": say("I did not recognise that province.", "Ye province samajh nahi aaya.", "یہ صوبہ سمجھ نہیں آیا۔"),
        "postal_code": say("A postal code has 4 to 6 digits.", "Postal code 4 se 6 digits ka hota hai.", "پوسٹل کوڈ 4 سے 6 ہندسوں کا ہوتا ہے۔"),
        "name": say("Please write your name in letters.", "Apna naam letters mein likhein.", "اپنا نام حروف میں لکھیں۔"),
    }.get(field, "")


def _money(value):
    try:
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal("0.00")


def _preview(state, cart, say, session_key):
    data = state["data"]
    shipping = _SHIPPING[data["shipping_method"]]
    total = _money(state.get("new_total") or (_money(cart.get("total") or cart.get("subtotal")) + shipping))
    payment = data.get("payment_method") or payment_methods()[0]
    lines = [say("Please check your order:", "Apna order check kar lein:", "اپنا آرڈر چیک کر لیں:"), cart_manage.summary(cart, session_key),
             f"Delivery ({data['shipping_method']}): Rs {shipping}", f"**Total: Rs {total}**", ""]
    if data.get("name"):
        lines.append(f"- {say('Name', 'Naam', 'نام')}: {data['name']}")
    if data.get("email"):
        lines.append(f"- Email: {data['email']}")
    place = ", ".join(str(data[k]) for k in ("shipping_address", "city", "province", "postal_code") if data.get(k))
    lines += [f"- Phone: {data['phone']}", f"- {say('Address', 'Pata', 'پتہ')}: {place}"]
    if data.get("notes"):
        lines.append(f"- Notes: {data['notes']}")
    lines += [f"- Payment: {'QR (Easypaisa, JazzCash, bank)' if payment == 'qr' else 'Card'}", "",
              say("Write 'confirm' to place the order, or 'cancel'. To change something write for example 'address: ...' or 'express'.",
                  "Order karne ke liye 'confirm' likhein, warna 'cancel'. Kuch badalna ho to likhein, jaise 'address: ...' ya 'express'.",
                  "آرڈر کرنے کے لیے 'confirm' لکھیں، ورنہ 'cancel'۔ کچھ بدلنا ہو تو لکھیں، جیسے 'address: ...' یا 'express'۔")]
    state.update(stage="confirm", total=str(total), key=uuid.uuid4().hex)
    return "\n".join(lines), [], ["confirm", "cancel"]


def _next(state, cart, user, session_key, say, before=""):
    """Ask for the next missing detail, or show the preview."""
    data, guest = state["data"], user is None or not user.is_authenticated
    _set_province(data)
    field = _missing(data, guest)
    if field is None:
        reply = _preview(state, cart, say, session_key)
    else:
        state.update(stage="collect", asking=field)
        question, chips = _question(field, say, data)
        reply = question, [], chips + ["cancel"]
    cache.set(_key(user, session_key), state, SECONDS)
    return (f"{before}\n\n{reply[0]}" if before else reply[0]), reply[1], reply[2]


def _start(user, session_key, say):
    cart = cart_manage.load(user)
    items = cart.get("items") or []
    if not items:
        page = f"[checkout page]({checkout_url()})"
        return say(f"Your cart is empty. Tell me a product to add, then order right here or on the {page}.",
                   f"Aap ki cart khali hai. Koi product batayein, wo add ho jayega. Phir order yahin ya {page} par ho jayega.",
                   f"آپ کی کارٹ خالی ہے۔ کوئی پروڈکٹ بتائیں، وہ شامل ہو جائے گی۔ پھر آرڈر یہیں یا {page} پر ہو جائے گا۔"), [], ["Show deals", "Trending products"]
    head = say("Your cart:", "Aap ki cart:", "آپ کی کارٹ:") + "\n" + cart_manage.summary(cart, session_key)
    gone = [i for i in items if i.get("is_available") is False]
    if gone:
        chips = [f"Remove {cart_manage._item_label(i)} from cart" for i in gone[:3]]
        return head + "\n\n" + say("Some items are not available any more. Remove them first.",
                                   "Kuch items ab available nahi. Pehle unhein hata dein.",
                                   "کچھ اشیاء اب دستیاب نہیں۔ پہلے انہیں ہٹا دیں۔"), [], [c for c in chips if len(c) <= 80]
    data, note = {}, ""
    if user is not None and user.is_authenticated:
        saved = run_tool("get_checkout_prefill", {}, user=user).get("data") or {}
        for field, name in (("shipping_address", "address"), ("city", "city"), ("postal_code", "postal_code"), ("phone", "phone")):
            value = _accept(field, saved.get(name) or saved.get(field))
            if value:
                data[field] = value
        if data.get("shipping_address"):
            note = "\n\n" + say("I will use your saved address.", "Aap ka saved pata istemal karunga.", "آپ کا محفوظ پتہ استعمال کروں گا۔")
    link = say(f"You can order right here, or on the [checkout page]({checkout_url()}).",
               f"Order yahin ho jayega, ya [checkout page]({checkout_url()}) par bhi kar sakte hain.",
               f"آرڈر یہیں ہو جائے گا، یا [checkout page]({checkout_url()}) پر بھی کر سکتے ہیں۔")
    return _next({"data": data}, cart, user, session_key, say, f"{head}\n\n{link}{note}")


def _place(state, user, session_key, say):
    key, data = _key(user, session_key), state["data"]
    if not cache.add(f"{key}:placing", 1, 60):          # a double click on confirm
        return say("Your order is being placed, one moment.", "Order lag raha hai, aik lamha.", "آرڈر لگ رہا ہے، ایک لمحہ۔"), [], []
    guest = user is None or not user.is_authenticated
    payment = data.get("payment_method") or payment_methods()[0]
    body = {k: data[k] for k in ("shipping_address", "city", "province", "postal_code", "phone", "notes", "shipping_method") if data.get(k)}
    body.update(payment_method=payment, expected_total=state["total"], idempotency_key=state["key"])
    try:
        if guest:
            # the preview showed the email and the customer confirmed it: the same as the tick on the checkout page
            body.update(name=data["name"], email=data["email"], email_confirmed=True)
            name, args, person = "guest_checkout_order", {"data": body, "session_key": cart_manage.guest_cart_key.get(),
                                                          "client_ip": turn.visitor_ip.get()}, None
        else:
            name, args, person = "checkout_order", {"data": body}, user
        with authz.confirmed_by_customer(name):
            order = run_tool(name, args, user=person).get("data") or {}
    except ToolError as exc:
        return _refused(exc, state, user, session_key, say)
    finally:
        cache.delete(f"{key}:placing")
    order = order.get("data") if isinstance(order.get("data"), dict) else order
    cache.delete(key)
    logger.info("[checkout] order placed in the chat (%s)", "guest" if guest else "customer")
    return _placed(order, payment, guest, say)


def _refused(exc, state, user, session_key, say):
    text, key = str(exc), _key(user, session_key)
    status = re.search(r"HTTP (\d{3})", text)
    logger.warning("[checkout] refused: HTTP %s", status[1] if status else "none")
    changed = re.search(r"'new_total': '([\d.]+)'", text)
    if changed:
        state["new_total"] = changed[1]
        head = say(f"The total changed to Rs {changed[1]}. Please check it again.", f"Total badal kar Rs {changed[1]} ho gaya hai. Dobara dekh lein.",
                   f"کل رقم بدل کر Rs {changed[1]} ہو گئی ہے۔ دوبارہ دیکھ لیں۔")
        return _next(state, cart_manage.load(user), user, session_key, say, head)
    if not status or status[1][0] == "5" or status[1] == "423":
        cache.set(key, state, SECONDS)     # same idempotency key: a second confirm can not make a second order
        return say("I did not get an answer from the store. Write 'confirm' to try again; it will not order twice.",
                   "Store se jawab nahi aaya. Dobara koshish ke liye 'confirm' likhein; order do baar nahi hoga.",
                   "اسٹور سے جواب نہیں آیا۔ دوبارہ کوشش کے لیے 'confirm' لکھیں؛ آرڈر دو بار نہیں ہوگا۔"), [], ["confirm", "cancel"]
    state.update(stage="collect", asking=None)
    cache.set(key, state, SECONDS)
    head = say("The order was not placed", "Order nahi hua", "آرڈر نہیں ہوا")
    foot = say("Correct it (for example 'phone: 03...') and write 'checkout' again.",
               "Theek kar ke (jaise 'phone: 03...') dobara 'checkout' likhein.", "درست کر کے دوبارہ 'checkout' لکھیں۔")
    return f"{head}: {public_error(exc)}\n{foot}", [], ["Checkout", "Show my cart"]


def _placed(order, payment, guest, say):
    number, total = order.get("order_number"), order.get("total_amount")
    lines = [say(f"Your order is placed. Order number: **{number}**. Total: Rs {total}.",
                 f"Aap ka order ho gaya. Order number: **{number}**. Kul raqam: Rs {total}.",
                 f"آپ کا آرڈر ہو گیا۔ آرڈر نمبر: **{number}**۔ کل رقم: Rs {total}۔")]
    if payment == "qr":
        accounts = [a for a in order.get("payment_accounts") or [] if isinstance(a, dict)]
        if accounts:
            lines += ["", say("Send the payment to one of these accounts:", "Payment in mein se kisi account par bhejein:",
                              "ادائیگی ان میں سے کسی اکاؤنٹ پر بھیجیں:")]
            lines += ["- " + ", ".join(str(v) for v in (a.get("method_display") or a.get("method"), a.get("account_holder_name"),
                                                       a.get("account_number"), a.get("bank_name"), a.get("iban")) if v) for a in accounts[:6]]
        else:
            lines += ["", say("The payment accounts are on your order page.", "Payment accounts aap ke order page par hain.",
                              "ادائیگی کے اکاؤنٹس آپ کے آرڈر پیج پر ہیں۔")]
        lines += ["", say("Then upload the payment screenshot on your order page within 10 minutes, or the order is cancelled.",
                          "Phir 10 minute ke andar order page par payment ka screenshot upload karein, warna order cancel ho jayega.",
                          "پھر 10 منٹ کے اندر آرڈر پیج پر ادائیگی کا اسکرین شاٹ اپلوڈ کریں، ورنہ آرڈر منسوخ ہو جائے گا۔")]
        label = say("Upload payment screenshot", "Payment screenshot upload karein", "اسکرین شاٹ اپلوڈ کریں")
        url = order.get("order_access_url") if guest else _site(f"/account/orders/{number}")
    else:
        lines += ["", say("Enter your card on the secure payment page to finish.", "Mukammal karne ke liye payment page par card ki details dein.",
                          "مکمل کرنے کے لیے پیمنٹ پیج پر کارڈ کی تفصیل دیں۔")]
        label, url = say("Pay now", "Payment karein", "ادائیگی کریں"), _site(f"/checkout?resume={number}")
    if guest:
        lines.append(say("The link to your order was also sent to your email.", "Order ka link aap ki email par bhi bhej diya hai.",
                         "آرڈر کا لنک آپ کی ای میل پر بھی بھیج دیا ہے۔"))
    if url:
        turn.add_link(label, url)            # a guest's link opens the order without login: shown once, never stored
    if url and not guest:
        lines.append(f"[{label}]({url})")
    return "\n".join(lines), [], [] if guest else ["Track my order"]


def handle(message, user=None, image=None, session_key=""):
    """(text, products, suggestions) or None."""
    text = (message or "").strip()
    if not base.enabled() or image:
        return None

    def say(english, roman, urdu=None):
        return _say(session_key, english, roman, urdu)

    key = _key(user, session_key)
    state = cache.get(key)
    wants = bool(_CHECKOUT.search(text)) and not _OTHER_JOB.search(
        re.sub(r"\b(show|dikha\w*)\b", " ", text, flags=re.I) if re.search(r"check[\s-]*out", text, re.I) else text)
    if state is None and not wants:
        return None
    if not cart_manage.has_cart(user):
        return (say(f"Open your cart (icon at the top) and then the [checkout page]({checkout_url()}).",
                    f"Upar cart icon se items dekh lein, phir [checkout page]({checkout_url()}) kholein.",
                    f"اوپر کارٹ کا نشان کھولیں، پھر [checkout page]({checkout_url()}) کھولیں۔"), [], []) if wants else None
    try:
        if state is None or (wants and not state.get("data")):
            return _start(user, session_key, say)
        if _CANCEL.match(text):
            cache.delete(key)
            return say("Okay, no order was placed. Your cart is unchanged.", "Theek hai, order nahi lagaya. Cart waisi hi hai.",
                       "ٹھیک ہے، آرڈر نہیں لگایا۔ کارٹ ویسی ہی ہے۔"), [], ["Checkout", "Show my cart"]
        if _CONFIRM.match(text):
            return _place(state, user, session_key, say) if state.get("stage") == "confirm" else None
        if wants:
            cart = cart_manage.load(user)
            if not cart.get("items"):
                cache.delete(key)
                return _start(user, session_key, say)
            state.pop("new_total", None)
            return _next(state, cart, user, session_key, say)

        asking = state.get("asking") if state.get("stage") == "collect" else None
        found, wrong = _read(text, asking)
        other = bool(_ELSE.search(text)) and not _LABEL.search(text) and not _PHONE.search(text)
        if other or not (found or wrong):
            # another question: answer it; the details stay, but an old preview can not be confirmed any more
            if state.get("stage") == "confirm":
                state.update(stage="collect", asking=None)
                cache.set(key, state, SECONDS)
            return None
        if not found:
            cache.set(key, state, SECONDS)
            question, chips = _question(wrong, say, state["data"]) if wrong == asking else ("", [])
            return f"{_problem(wrong, say)} {question}".strip(), [], chips + ["cancel"]
        state["data"].update(found)
        if "city" in found and "province" not in found:
            state["data"].pop("province", None)
        state.pop("new_total", None)
        return _next(state, cart_manage.load(user), user, session_key, say, _problem(wrong, say) if wrong and wrong != asking else "")
    except ToolError as exc:
        logger.warning("[checkout] store not reachable: %s", type(exc).__name__)
        return (say("Checkout is not available in the chat right now. Please use the ", "Chat mein checkout abhi nahi ho raha. Ye page istemal karein: ",
                    "چیٹ میں چیک آؤٹ ابھی دستیاب نہیں۔ یہ صفحہ استعمال کریں: ") + f"[checkout page]({checkout_url()}).", [], ["Checkout"])


def reminder(user, session_key):
    """Added to other answers while a checkout is open."""
    return _say(session_key, "Your checkout is still open: write 'checkout' to continue.",
                "Aap ka checkout abhi khula hai: jari rakhne ke liye 'checkout' likhein.",
                "آپ کا چیک آؤٹ ابھی کھلا ہے: جاری رکھنے کے لیے 'checkout' لکھیں۔")
