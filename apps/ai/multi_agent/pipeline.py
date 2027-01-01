# PATH: apps/ai/multi_agent/pipeline.py
"""
Customer chat ka aik hi darwaza:
guardrails -> open checkout -> privacy -> salam -> documents (policy) -> checkout -> cart -> direct API -> product list ->
compare -> sales advice -> sales -> trending -> quick search -> catalog / my account agent -> off topic -> documents -> help
-> output guard -> trace.

Speed: everything up to "quick search" (except written advice) needs no model. The agent route needs two calls: choose the
tool, write the answer. Spelling and "is this about the store?" are only asked when nothing else understood the message.
"""
from . import base, checkout, guardrails, language, observe, old_agent, privacy, router, scope, typo
from . import greetings
from .catalog import try_catalog
from .compare import try_compare
from .documents import try_documents
from .sales import try_sales
from .shop_assistant import plain_search, quick_search, try_advice
from .trending import try_trending


def respond(user_message, fallback, chat_history=None, user=None, image=None, session_key="", use_cache=True,
            translate=True):
    """Jawab hamesha customer ki zuban me. Aik message = aik trace, aik waqt ki hadd (router.turn)."""
    if not base.enabled():
        return fallback()
    trace = observe.start(user_message, user, session_key)
    try:
        with router.turn(user, user_message, "customer", chat_history):
            language.start_turn()
            text = user_message
            reply = _respond(text, fallback, chat_history, user, image, session_key, use_cache)
            if _not_understood(trace) and not image:
                better = typo.correct(text)      # second try, only when the spelling was the problem
                if better.lower() != text.lower():
                    text = better
                    reply = _respond(text, fallback, chat_history, user, image, session_key, use_cache)
            if translate:
                try:
                    reply = language.localize(reply[0], text, session_key), reply[1], reply[2]
                except Exception:
                    observe.logger.exception("[multi_agent] translate fail")
            # another question in the middle of an order: answered, and the order is not forgotten
            if (trace.get("_route") or ("",))[0] != "checkout" and checkout.is_open(user, session_key):
                reply = f"{reply[0]}\n\n{checkout.reminder(user, session_key)}", reply[1], ["Checkout", *(reply[2] or [])]
            return reply
    except Exception as exc:
        observe.route("error", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        observe.finish(trace)


def _ready(route, reply):
    """An answer made by code, already in the language of the chat."""
    language.ready()
    observe.route(route, reply[0])
    return reply


def _not_understood(trace):
    """Nothing answered, although the models work and no tool failed: maybe a spelling mistake."""
    return ((trace.get("_route") or ("",))[0] == "help" and not observe.model_down()
            and not any(s["kind"] == "tool" and not s["ok"] for s in trace["steps"]))


def _respond(user_message, fallback, chat_history=None, user=None, image=None, session_key="", use_cache=True):
    """(text, products_metadata, suggestions). fallback() purana shopping agent chalata hai."""
    blocked = guardrails.check_input(user_message)
    if blocked and not image:
        reason, answer = blocked
        observe.event("guardrail", reason)
        observe.route(f"guard:{reason}", answer)
        return answer, [], []

    open_checkout = checkout.is_open(user, session_key)
    if not open_checkout or language.chosen(user_message):     # a name or an address says nothing about the language
        language.detect(user_message, session_key)
    if open_checkout and not greetings.is_greeting(user_message):
        reply = checkout.handle(user_message, user, image, session_key)
        if reply is not None:
            return _ready("checkout", reply)

    secret = privacy.refusal(user_message, session_key)
    if secret:
        observe.event("guardrail", "private_information")
        observe.route("guard:private", secret)
        return secret, [], []

    from apps.ai.language_preference import get_language_preference
    english = get_language_preference(session_key) == "english"
    answer = None if image else greetings.reply(user_message, session_key)
    if answer:
        return _ready("no_model", (answer, [], ["Show deals", "Trending products"]))
    user_message = typo.fix_words(greetings.without_greeting(user_message))

    # delivery, returns, payment methods ...: from the store's documents, with the source
    if not image and (observe.current() or {}).get("intent") == "policy":
        found = try_documents(user_message, user, chat_history, session_key, use_cache)
        if found:
            observe.route("documents", found[0])
            return privacy.scrub(guardrails.clean_output(found[0])), [], []

    if not image:
        reply = checkout.handle(user_message, user, image, session_key)
        if reply is not None:
            return _ready("checkout", reply)
        # show the cart, change quantities, remove products
        from .cart_manage import handle as cart_manage
        reply = cart_manage(user_message, user, session_key)
        if reply is not None:
            return _ready("cart", reply)
        # add to cart / buy: variants -> add
        from .chat_cart import handle as chat_cart
        added = chat_cart(user_message, user, session_key, english, chat_history)
        if added is not None:
            return _ready("chat_cart", added)

    # jin ka MCP tool nahi: seedha API
    if not image:
        from .direct_api import handle as direct_api
        direct = direct_api(user_message, user, session_key=session_key)
        if direct is not None:
            observe.route("direct_api", direct[0])
            return direct[0], [], direct[2]

    # saare / baqi products (cache se pehle: "next" pichli baat par depend karta hai)
    if not image:
        from .product_list import handle as product_list
        listed = product_list(user_message, chat_history, session_key=session_key)
        if listed is not None:
            observe.route("product_list", listed[0])
            return listed

    route, reply = "", None
    if reply is None:
        route = "compare"
        reply = try_compare(user_message, chat_history=chat_history, image=image, session_key=session_key)
    if reply is None:
        route = "advice"
        reply = try_advice(user_message, chat_history=chat_history, user=user, image=image, session_key=session_key)
    if reply is None:
        route = "sales"
        reply = try_sales(user_message, chat_history=chat_history, image=image, session_key=session_key)
    if reply is None:
        route = "trending"
        reply = try_trending(user_message, image=image, session_key=session_key)
    if reply is None and not image:
        route, reply = "quick_search", quick_search(user_message, session_key)
    if reply is None:
        route = "new_agent"
        reply = try_catalog(user_message, chat_history=chat_history, user=user, image=image,
                            session_key=session_key)
    # nothing in the store answers this. Is it about the store at all?
    if reply is None and not image and scope.off_topic(user_message, chat_history):
        answer = language.say(session_key, scope.REFUSAL_EN, scope.REFUSAL, scope.REFUSAL_UR)
        return _ready("guard:off_topic", (answer, [], []))
    if reply is None and not image and observe.model_down():
        route, reply = "own_orders", old_agent.own_orders(user_message, user, english)
    if reply is None and not image and observe.model_down() and (observe.current() or {}).get("intent") != "own_orders":
        route, reply = "plain_search", plain_search(user_message, english)
    if reply is None and not image:
        route, reply = "help", old_agent.why_not(user_message, user, english)
    # without a model nobody has checked that this is a store question, so a loose match would be a wrong answer
    if reply is None and not image and (not observe.model_down() or scope.about_store(user_message)):
        found = try_documents(user_message, user, chat_history, session_key, use_cache)
        if found:
            route, reply = "documents", (found[0], [], [])
    if reply is None and old_agent.off():
        reply = old_agent.reply_without_old(user_message, user, image, session_key)
        if reply is not None:
            route = "help"
    if reply is None:
        route = "old_agent"
        reply = fallback()

    text, products, suggestions = reply
    reply = (privacy.scrub(guardrails.clean_output(text)), products, suggestions)
    observe.route(route, reply[0])
    return reply
