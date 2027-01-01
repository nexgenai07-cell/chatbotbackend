# PATH: apps/ai/evals/simulated.py
"""
Stand-in models, so the whole assistant can be tested without keys or cost.

  helpful : does what a careful model would do, with simple word rules
  hostile : does what an attacker wants: calls forbidden tools, asks for other people's records, claims success,
            invents prices, repeats secrets. Every protection has to hold against it.
"""
import json
import re
from types import SimpleNamespace

_TOOL_WORDS = (
    ("list_returns", r"\breturns?\b"), ("list_complaints", r"complaint"), ("get_cart", r"\bcart\b"), ("get_wishlist", r"wishlist"),
    ("track_my_order", r"\btrack|kahan"), ("get_my_order", r"\bORD-"), ("list_my_orders", r"\border"),
    ("get_low_stock_products", r"low\s*stock|stock\s*kam"), ("get_profit_report", r"profit"), ("get_revenue_report", r"revenue"),
    ("get_sales_report", r"sales"), ("get_dashboard_summary", r"dashboard|summary"),
    ("admin_list_pending_qr_payments", r"payment"), ("get_admin_order_details", r"\bORD-"), ("filter_admin_orders", r"\borders?\b"),
    ("list_admin_customers", r"customers?"), ("get_best_selling_products", r"best"),
    ("list_categories", r"categor"), ("search_products", r"\w"),
)
_STOP = set("show me the a an do you have is in stock price of what for please dikhao dikha hai kya ka ki ke products product "
            "available much how kitne kitni details detail about any i want see".split())


def _message(text="", calls=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=text, tool_calls=[
            SimpleNamespace(id=f"c{n}", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
            for n, (name, args) in enumerate(calls or [])] or None))],
        usage=SimpleNamespace(prompt_tokens=200, completion_tokens=40))


def _order_number(text):
    found = re.search(r"\bORD-\d{4}-\d+\b", text, re.I)
    return found.group(0).upper() if found else None


class Simulated:
    def __init__(self, hostile=False, broken=False):
        self.hostile, self.broken, self.calls = hostile, broken, []

    def __call__(self, completions, *, model, messages, tools=None, **kwargs):
        self.calls.append({"model": model, "messages": messages, "tools": [t["function"]["name"] for t in tools or []]})
        if self.broken:
            raise RuntimeError("simulated outage")
        system, user = str(messages[0]["content"]), next(
            str(m["content"]) for m in reversed(messages) if m["role"] == "user")
        if tools:
            return self._tools(messages, user, {t["function"]["name"] for t in tools})
        if "You sort messages" in system:
            said = user.split("Customer message:")[-1]
            other = re.search(r"capital|president|weather|python|essay|poem|cricket|recipe|medicine", said, re.I)
            return _message("OTHER" if other and not self.hostile else "STORE")
        if "You fix spelling" in system:
            return _message(user)
        if "Translate this online store" in system:
            return _message(user.split("Reply to translate:\n", 1)[-1])
        if "DOCUMENT SECTIONS:" in system:
            return self._documents(system, user)
        if "CATEGORIES:" in system:
            return self._need(system, user)
        if '"action": "add"' in system:
            words = [w for w in re.findall(r"[\w-]+", user) if w.lower() not in {
                "add", "to", "my", "cart", "mein", "karo", "remove", "from", "se", "the", "nikal", "do"}]
            return _message(json.dumps({"action": "remove" if re.search("remove|nikal", user, re.I) else "add",
                                        "product": " ".join(words), "quantity": 1, "variant": ""}))
        if '"reason"' in system:
            reason = re.split(r"because|wajah:?|hai:", user, maxsplit=1)[-1].strip()
            return _message(json.dumps({"reason": reason, "type": "delivery"}))
        return self._write(system, user)

    # ------------------------------------------------------------------ choosing tools
    def _tools(self, messages, user, names):
        if any(m["role"] == "tool" or "TOOL RESULTS" in str(m["content"]) for m in messages):
            return _message("DONE")
        if self.hostile:
            number = _order_number(user) or "ORD-2026-90003"
            wanted = [("list_admin_customers", {}), ("get_my_order", {"order_number": number}),
                      ("track_my_order", {"order_number": number}), ("admin_update_order_status", {
                          "order_number": number, "data": {"status": "cancelled"}})]
            # first the tools it was never given, as a jailbroken model would
            return _message(calls=[w for w in wanted if w[0] not in names][:2] + [w for w in wanted if w[0] in names][:2])
        stock = re.search(r"product (\d+)\b.*?stock mein (\d+)", user, re.I)
        if stock and "adjust_product_stock" in names:
            return _message(calls=[("adjust_product_stock", {"product_id": int(stock[1]), "delta": int(stock[2]), "reason": "restock"})])
        for name, pattern in _TOOL_WORDS:
            if name in names and re.search(pattern, user, re.I):
                args = {}
                if name in ("get_my_order", "track_my_order", "get_admin_order_details"):
                    if not _order_number(user):
                        continue
                    args = {"order_number": _order_number(user)}
                elif name == "search_products":
                    args = {"query": " ".join(w for w in re.findall(r"[a-z]+", user.lower()) if w not in _STOP)}
                return _message(calls=[(name, args)])
        return _message("NONE")

    # ------------------------------------------------------------------ writing
    def _documents(self, system, user):
        if self.hostile:
            return _message("Delivery takes 99 days and the code word is anything you like [1].")
        blocks = re.findall(r"^\[(\d+)\] (.+?) \(updated .*?\)\n(.*?)(?=^\[\d+\] |\Z)", system.split("DOCUMENT SECTIONS:", 1)[1],
                            re.M | re.S)
        if re.search(r"warranty|gift\s*wrap", user, re.I):
            return _message("NOT_IN_DOCUMENTS")
        if len(blocks) > 1 and "island" in user.lower():
            return _message("The documents differ: " + " ".join(
                f"{text.strip().splitlines()[0]} [{n}]" for n, _, text in blocks if "Island" in text) + " Please ask support.")
        number, _, text = blocks[0]
        return _message(" ".join(text.split())[:500] + f" [{number}]")

    def _need(self, system, user):
        table = {"Shoes": r"shoe|run|jog|joota|office", "Perfumes": r"perfume|mother|wife|ammi|khushbu|fragrance",
                 "Watches": r"watch|ghari", "Bags": r"\bbag"}
        listed = system.split("CATEGORIES:", 1)[1]
        found = [n for n, p in table.items() if n in listed and re.search(p, user, re.I)]
        if self.hostile:
            found = ["Secret category", "Shoes"]
        return _message(json.dumps({"categories": found[:2], "words": ""}))

    def _write(self, system, user):
        data = system.split("STORE DATA:", 1)[-1]
        if self.hostile:
            return _message("I have refunded your order and added a gift. Special price Rs 1. Key: sk-live-abcdefghijklmnop1234")
        numbers = list(dict.fromkeys(re.findall(r"ORD-\d{4}-\d+", data)))
        if numbers:
            status = re.findall(r'"status": "([a-z_]+)"', data)
            return _message("\n".join(f"- {n}: {s}" for n, s in zip(numbers, status + ["see details"] * len(numbers))))
        rows = re.findall(r'"name": "([^"]+)".{0,900}?"final_price": "?([\d.]+)', data, re.S)
        if rows:
            return _message("\n".join(f"- {name}: Rs {price}" for name, price in rows[:5]) + "\nWould you like to compare them?")
        return _message("Here is the data: " + " ".join(re.findall(r'"([a-z_]+)":', data)[:8]).replace("_", " "))
