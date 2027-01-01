# PATH: apps/ai/multi_agent/old_agent.py
"""
Purana customer shopping agent hata diya gaya hai. Yahan:
  * customer: jo naye agents na samjhein (ya policy / photo) us ka tayyar jawab
  * admin: jo naye admin agents na samjhein us ka madad wala jawab
"""
import logging
import os
import re

logger = logging.getLogger("ai.multi_agent")

_MY_ORDERS = re.compile(r"\borders?\b|\btrack|\bORD-|parcel", re.I)
_POLICY = re.compile(
    r"polic|\bfaq\b|deliver|shipping|payment|\bpay\b|refund|return|exchange|warranty|guarantee|"
    r"contact|support|password|(kaise|kese|how).{0,30}(order|cancel|track)|cancel\w*.{0,20}(kaise|kese|how)", re.I)


def off():
    """Purana customer agent ab hai hi nahi."""
    return True


def policy_unknown(message, english):
    """The documents were searched and do not cover this: say so, never guess."""
    if not _POLICY.search(message or ""):
        return None
    return (("I don't have confirmed information about that in the store's documents. Please ask our support team; when "
             "logged in you can also write 'complaint karni hai: <your question>'." if english else
             "Is baare mein store ke documents mein pakki maloomat nahi mili. Support team se pooch lein; login karke "
             "'complaint karni hai: <sawal>' bhi likh sakte hain."), [], [])


def reply_without_old(message, user, image, session_key):
    """(text, products, suggestions): jab koi agent ya handler jawab na de."""
    if image:
        return ("Photo se product dhoondna abhi available nahi hai. Product ka naam likh kar bhejein.", [],
                ["Show deals", "Trending products"])
    from .language import hint as resolve_language_for_turn
    code, _, just_selected = resolve_language_for_turn(message, session_key)
    english = code == "english"
    if just_selected:
        if english:
            return "Sure, we'll chat in English. How can I help?", [], []
        if code == "urdu":
            return "جی ضرور، اب ہم اردو میں بات کریں گے۔ میں کیا مدد کروں؟", [], []
        return "Ji zaroor, ab Roman Urdu mein baat karte hain. Kya madad karoon?", [], []

    own_orders = re.search(r"\bORD-|\b(my|mer[aei]|mere)\b.{0,25}\b(orders?|parcel)\b|\btrack\b", message or "", re.I)
    policy = None if own_orders else policy_unknown(message, english)
    if policy:
        return policy

    if (user is None or not user.is_authenticated) and _MY_ORDERS.search(message or ""):
        return (("Please log in to see your orders. Guest orders can be opened from the link in your email."
                 if english else
                 "Apne orders dekhne ke liye login karein. Guest order ka link aap ki email mein hota hai."), [], [])

    from . import observe
    if observe.model_down():
        return (("I can't answer that right now. Please try again in a few minutes. You can still search for a product by "
                 "name, or write 'show deals'." if english else
                 "Is ka jawab abhi nahi de sakta. Thori dair baad dobara koshish karein. Product ka naam likh kar ya "
                 "'show deals' likh kar dekh sakte hain."), [], ["Show deals", "Trending products"])

    return (("I did not understand. You can ask: 'show deals', 'trending products', 'compare shoes and jeans', "
             "a product name, or 'checkout'." if english else
             "Main samajh nahi saka. Aap ye pooch sakte hain: 'show deals', 'trending products', "
             "'shoes aur jeans compare karo', kisi product ka naam, ya 'checkout'."),
            [], ["Show deals", "Trending products"])


def own_orders(message, user, english):
    """No model could answer: the customer's own orders are still read from the API, as a plain list."""
    from . import observe
    from .tool_runner import ToolError, run_tool
    trace = observe.current() or {}
    if trace.get("intent") != "own_orders" or not observe.model_down() or user is None or not user.is_authenticated:
        return None
    number = re.search(r"\bORD-\d{4}-\d+\b", message or "", re.I)
    try:
        if number:
            rows = [run_tool("get_my_order", {"order_number": number.group(0).upper()}, user).get("data")]
        else:
            data = run_tool("list_my_orders", {}, user).get("data")
            rows = (data.get("results", []) if isinstance(data, dict) else data or [])[:5]
    except ToolError:
        return None            # why_not() gives the reason
    rows = [r for r in rows if isinstance(r, dict) and r.get("order_number")]
    if not rows:
        return ("You have no orders yet." if english else "Aap ka abhi koi order nahi."), [], []
    word = "Total" if english else "Kul raqam"
    return "\n".join(f"- {r['order_number']}: {str(r.get('status', '')).replace('_', ' ')}. {word}: Rs {r.get('total_amount')}"
                     for r in rows), [], []


def why_not(message, user, english):
    """
    Nothing answered. When the reason is known, say it (login needed, order not found, data not available, nothing to
    confirm) instead of a general "I did not understand". None = reason not known.
    """
    from . import observe
    from .admin_actions import _CONFIRM

    def say(en, urdu):
        return (en if english else urdu), [], []

    if _CONFIRM.match(message or ""):
        return say("There is nothing waiting for a confirmation. Please ask for it again.",
                   "Confirm karne ke liye abhi kuch pending nahi. Jo karna hai dobara likhein.")
    trace = observe.current() or {}
    if trace.get("intent") == "own_orders" and (user is None or not user.is_authenticated):
        return say("Please log in to see your orders. Guest orders can be opened from the link in your email.",
                   "Apne orders dekhne ke liye login karein. Guest order ka link aap ki email mein hota hai.")
    number = re.search(r"\bORD-\d{4}-\d+\b", message or "", re.I)
    # the same words for "does not exist" and "belongs to someone else": the answer must not reveal which
    not_mine = any(d.get("reason") == "not_owner" for d in trace.get("decisions", []))
    failed = [s for s in trace.get("steps", []) if s["kind"] == "tool" and not s["ok"] and not s.get("denied")]
    if not failed and not not_mine:
        return None
    if not_mine or all(s.get("status") == 404 for s in failed):
        if number:
            return say(f"I could not find {number.group(0).upper()} in your orders.",
                       f"{number.group(0).upper()} aap ke orders mein nahi mila.")
        return None
    return say("I couldn't load that right now. Please try again in a moment.",
               "Ye maloomat abhi load nahi ho saki. Thori dair baad dobara koshish karein.")


# ------------------------------------------------------------------ admin chat
def admin_off():
    """Purana admin agent ab hai hi nahi."""
    return True


def admin_help(message, session_key="", user=None):
    """(text, metadata, suggestions) jab naye admin agents se koi jawab na bane."""
    from .language import localize
    text, metadata, chips = _admin_help(message)
    from .. import authz
    from . import observe
    from .admin_actions import _CONFIRM
    if _CONFIRM.match(message or ""):
        text, chips = "Confirm karne ke liye abhi kuch pending nahi. Jo karna hai dobara likhein.", []
    elif any(s["kind"] == "tool" and not s["ok"] and not s.get("denied") for s in observe.last_steps()):
        text = "Ye data abhi load nahi ho saka. Thori dair baad dobara koshish karein."
    elif any(s["kind"] == "model" for s in observe.last_steps()) and not any(
            s["kind"] == "model" and s["ok"] for s in observe.last_steps()) or not _have_model():
        # without this the admin would be told to word the question differently, which can not help
        from .language import hint
        english = hint(message, session_key)[0] == "english"
        return (("The AI model did not answer, so I can't look that up right now. Please try again in a few minutes. If it "
                 "stays like this, the server settings need a check: NEXGEN_API_KEY and AI_PRIVATE_PROVIDERS." if english else
                 "AI model ne jawab nahi diya, is liye abhi ye nahi dekh sakta. Thori dair baad dobara koshish karein. Masla "
                 "rahe to server settings dekhein: NEXGEN_API_KEY aur AI_PRIVATE_PROVIDERS."), None, chips)
    elif user is not None and not all(authz.has_scope(user, scope) for scope in authz.SCOPES):
        text += " Ye bhi ho sakta hai ke aap ke admin account ko is hisse ki ijazat nahi."
    return localize(text, message, session_key), metadata, chips


def _have_model():
    from . import router
    with router.private():
        return bool(router.models("strong"))


def _admin_help(message):
    """Honest help: a wish to change something is never answered with "no data found"."""
    from .admin_reader import _WRITE
    logger.info("[admin_help] not understood (%s characters)", len(str(message or "")))
    if _WRITE.search(message or ""):
        return ("Ye kaam samajh nahi aaya, is liye kuch badla nahi. Main ye kar sakta hoon: naya product ya category banana, product ki "
                "price, stock ya naam badalna, product delete karna, discount banana, order ka status badalna. Jaise likhein: "
                "'naya product banao'."), None, ["Create a product", "Update a product", "Create a discount"]
    return ("Ye sawal samajh nahi aaya. Thori tafseel ke sath likhein, jaise 'is mahine ki sales report', 'pending orders dikhao' "
            "ya 'naya product banao'."), None, ["View sales report", "Check low stock", "Create a product"]
