# PATH: apps/ai/authz.py
"""
CENTRAL PERMISSIONS for the assistant. The language model is never asked whether something is allowed.

Every MCP tool call (multi_agent/tool_runner.run_tool) and every direct API call (multi_agent/direct_api.call) passes
through this file before anything runs. After it, the REST API still checks the user's own token as before.

Rules
  * The role comes from the user object that the server loaded from the login, never from the message or the model.
  * Deny by default: a tool or path that is not listed here can not run.
  * A customer reaches only their own orders, returns and complaints (checked in the database).
  * Admin work is split into scopes. An admin with none of the "ai_..." groups has every scope (as before). As soon as
    one is assigned in Django admin > Users > Groups, only the assigned scopes work.
  * Sending customer data outside the store needs a stored approval (disclosure.py), whoever asks.
"""
import contextlib
import contextvars
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger("ai.authz")

GUEST, CUSTOMER, ADMIN = "guest", "customer", "admin"

SCOPES = {
    "catalog": "Products, categories, stock, discounts, sale campaigns, reviews",
    "orders": "Orders and returns",
    "customers": "Customer list, complaints, notifications to customers",
    "reports": "Sales, revenue and profit reports, internal documents",
    "payments": "Payment proofs, payment accounts, refunds",
    "store": "Store settings, social posts, WhatsApp logs, audit log",
    "disclosure": "Request or approve sending customer data outside the store",
}
GROUP_PREFIX = "ai_"

# which chat is talking: "customer", "admin", or None (management commands, tests)
channel = contextvars.ContextVar("ai_channel", default=None)


# ------------------------------------------------------------------ tool policy
@dataclass(frozen=True)
class Rule:
    guest: bool = False
    customer: bool = False
    admin: str = ""               # the scope an admin needs; "*" = any admin; "" = not for admins
    write: bool = False


def _names(text):
    return text.split()


TOOLS = {}


def _add(names, **kwargs):
    for name in _names(names):
        assert name not in TOOLS, name
        TOOLS[name] = Rule(**kwargs)


# public catalogue
_add("""search_products get_product list_products suggest_products list_categories get_category list_product_reviews
        list_product_variants compare_products get_product_price check_product_availability get_related_products
        get_price_range list_active_sales recommend_products search_knowledge_base""",
     guest=True, customer=True, admin="*")
# cart and wishlist: a guest uses the website's own cart key, a customer uses the login
_add("get_cart get_wishlist", guest=True, customer=True)
_add("""add_to_cart update_cart_item remove_cart_item clear_cart apply_coupon remove_coupon add_to_wishlist
        remove_from_wishlist bulk_remove_from_wishlist clear_wishlist""", guest=True, customer=True, write=True)
# the customer's own account
_add("""list_my_orders get_my_order track_my_order get_checkout_prefill get_my_order_stats""", customer=True)
_add("get_my_profile", customer=True, admin="*")
_add("""cancel_my_order create_order_return create_complaint create_product_review update_product_review
        save_customer_address update_my_profile""", customer=True, write=True)
# placing an order: only from checkout.py, after the customer saw the preview and confirmed it (see confirmed_by_customer)
_add("checkout_order", customer=True, write=True)
_add("guest_checkout_order", guest=True, write=True)
CONFIRMED_ONLY = frozenset({"checkout_order", "guest_checkout_order"})
# both roles; the API returns only what belongs to the caller
_add("list_returns get_return_details", customer=True, admin="orders")
_add("list_complaints get_complaint_details list_complaint_messages", customer=True, admin="customers")
_add("post_complaint_message", customer=True, admin="customers", write=True)
_add("list_notifications get_notification", customer=True, admin="*")
_add("mark_notification_read mark_all_notifications_read", customer=True, admin="*", write=True)
_add("validate_discount", customer=True, admin="catalog")
_add("delete_product_review", customer=True, admin="catalog", write=True)
# admin: catalogue
_add("""get_low_stock_products get_inventory_alerts list_discounts get_discount check_discount_code
        list_admin_product_reviews check_product_name check_product_sku check_category_name list_sale_campaigns
        get_sale_campaign""", admin="catalog")
_add("""create_product update_product partial_update_product delete_product bulk_delete_products adjust_product_stock
        create_category update_category partial_update_category delete_category bulk_delete_categories
        create_discount update_discount delete_discount bulk_delete_discounts moderate_product_review
        create_product_variant update_product_variant delete_product_variant adjust_variant_stock
        set_primary_product_image update_product_image delete_product_image
        create_sale_campaign update_sale_campaign delete_sale_campaign add_product_to_sale remove_product_from_sale""",
     admin="catalog", write=True)
# admin: orders, returns
_add("list_admin_orders filter_admin_orders get_admin_order_details", admin="orders")
_add("admin_update_order_status admin_update_return_status bulk_update_order_status bulk_update_return_status",
     admin="orders", write=True)
# admin: customers
_add("list_admin_customers get_admin_customer_details get_open_complaints_count list_customer_behavior",
     admin="customers")
_add("""admin_update_complaint_status admin_respond_to_complaint bulk_update_complaint_status send_notification""",
     admin="customers", write=True)
# admin: reports
_add("""get_dashboard_summary get_sales_report get_revenue_report get_profit_report get_orders_analytics
        get_best_selling_products get_low_performing_products get_customer_growth generate_store_report""",
     admin="reports")
# admin: payments
_add("""admin_list_pending_qr_payments admin_list_qr_payments admin_get_qr_payment_stats admin_get_payment_qr_image
        list_pending_refunds list_payment_accounts""", admin="payments")
_add("""admin_approve_qr_payment admin_reject_qr_payment admin_bulk_approve_qr_payments admin_bulk_reject_qr_payments
        mark_refund_sent""", admin="payments", write=True)
# admin: store
_add("get_my_store search_audit_logs", admin="store")
_add("update_my_store partial_update_my_store", admin="store", write=True)

# Never available to the assistant, for anyone: logins, passwords, codes, account removal, card payments, raw files.
BLOCKED = frozenset(_names("""register_user login_user google_login logout_user refresh_access_token request_password_reset
    confirm_password_reset upload_profile_picture delete_my_account request_password_change confirm_password_change
    request_set_password confirm_set_password list_my_sessions revoke_session revoke_all_sessions
    request_account_reactivation confirm_account_reactivation enable_two_factor verify_two_factor_setup
    disable_two_factor two_factor_login_verify send_verification_email verify_email send_phone_verification
    verify_phone request_email_change confirm_email_change request_phone_change confirm_phone_change
    create_payment_intent upload_qr_payment_proof extend_qr_upload_time get_payment_qr_image
    create_complaint_with_attachment upload_product_image admin_upload_payment_qr_image admin_delete_payment_qr_image
    track_customer_behavior export_analytics_csv admin_reinstate_order"""))

# ------------------------------------------------------------------ direct API policy: first match wins
_PATHS = tuple((re.compile(pattern), rule) for pattern, rule in (
    # public / customer
    (r"^GET products/(price-range|\d+/related|sales/active(/products)?|cart-suggestions)/$",
     Rule(guest=True, customer=True, admin="*")),
    (r"^GET payments/accounts/$", Rule(customer=True, admin="payments")),
    (r"^GET orders/(stats|dashboard-summary|status-counts)/$", Rule(customer=True)),
    # admin
    (r"^GET (admin/payments/|admin/orders/refunds/)", Rule(admin="payments")),
    (r"^(POST|PATCH|PUT|DELETE) admin/payments/", Rule(admin="payments", write=True)),
    (r"^POST admin/orders/[A-Z0-9-]+/refund/$", Rule(admin="payments", write=True)),
    (r"^POST admin/orders/(bulk-status|[A-Z0-9-]+/resend-link)/$", Rule(admin="orders", write=True)),
    (r"^PATCH admin/orders/[A-Z0-9-]+/guest-email/$", Rule(admin="disclosure", write=True)),
    (r"^POST admin/returns/bulk-status/$", Rule(admin="orders", write=True)),
    (r"^POST admin/complaints/bulk-status/$", Rule(admin="customers", write=True)),
    (r"^GET (admin/audit-logs/|admin/whatsapp/|social/|stores/)", Rule(admin="store")),
    (r"^(POST|PATCH|PUT|DELETE) (social/|stores/me/onboarding/)", Rule(admin="store", write=True)),
    (r"^POST whatsapp/send/$", Rule(admin="disclosure", write=True)),
    (r"^GET analytics/export/$", Rule(admin="disclosure")),
    (r"^GET analytics/", Rule(admin="reports")),
    (r"^GET products/sales/", Rule(admin="catalog")),
    (r"^POST products/$", Rule(admin="catalog", write=True)),        # new product with a picture
    (r"^(POST|PATCH|PUT|DELETE) products/sales/", Rule(admin="catalog", write=True)),
))


# ------------------------------------------------------------------ the decision
@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str                   # short code, safe to log
    role: str
    scope: str = ""
    write: bool = False


class NotAllowed(Exception):
    """Raised before anything runs. str() is safe to show."""

    def __init__(self, decision, message="You do not have permission for this."):
        super().__init__(message)
        self.decision = decision


def role_of(user):
    """guest / customer / admin, from the server's own user record."""
    if user is None or not getattr(user, "is_authenticated", False) or not user.is_active:
        return GUEST
    if user.role == "admin":
        # an admin account that opens the shop's customer chat gets no admin powers there
        return GUEST if channel.get() == "customer" else ADMIN
    return CUSTOMER if user.role == "customer" else GUEST


def scopes_of(user):
    if role_of(user) != ADMIN:
        return frozenset()
    cached = getattr(user, "_ai_scopes", None)
    if cached is None:
        named = {name[len(GROUP_PREFIX):] for name in user.groups.filter(
            name__startswith=GROUP_PREFIX).values_list("name", flat=True)}
        cached = frozenset(named & set(SCOPES)) or frozenset(SCOPES)
        user._ai_scopes = cached
    return cached


def has_scope(user, scope):
    return role_of(user) == ADMIN and (scope == "*" or scope in scopes_of(user))


def _owns(user, args):
    """A customer's order / return / complaint number is a claim, not proof: look the owner up."""
    from apps.orders.models import Order
    from apps.returns.models import Complaint, Return
    data = args.get("data") if isinstance(args.get("data"), dict) else {}
    number = args.get("order_number") or data.get("order") or data.get("order_number")
    if number and not Order.objects.filter(order_number=str(number), customer__user_id=user.pk).exists():
        return False
    for key, model in (("return_id", Return), ("complaint_id", Complaint)):
        if args.get(key) is not None:
            try:
                if not model.objects.filter(pk=int(args[key]), customer__user_id=user.pk).exists():
                    return False
            except (TypeError, ValueError):
                return False
    return True


def _decide(rule, user, args):
    role = role_of(user)
    if rule is None:
        return Decision(False, "not_listed", role)
    if role == GUEST:
        return Decision(rule.guest, "ok" if rule.guest else "login_required", role, write=rule.write)
    if role == CUSTOMER:
        if not rule.customer:
            return Decision(False, "admin_only", role, rule.admin, rule.write)
        if not _owns(user, args or {}):
            return Decision(False, "not_owner", role, write=rule.write)
        return Decision(True, "ok", role, write=rule.write)
    if not rule.admin:
        return Decision(False, "customer_only", role, write=rule.write)
    if not has_scope(user, rule.admin):
        return Decision(False, "missing_scope", role, rule.admin, rule.write)
    return Decision(True, "ok", role, rule.admin, rule.write)


def _record(target, decision, user):
    from .multi_agent import observe
    observe.decision(target, decision.allowed, decision.reason, decision.role, decision.scope)
    if not decision.allowed:
        logger.warning("[authz] DENY %s role=%s reason=%s scope=%s user=%s", target, decision.role, decision.reason,
                       decision.scope or "-", getattr(user, "pk", None))


_MESSAGES = {
    "login_required": "Please log in to use this.",
    "missing_scope": "Your admin account does not have permission for this area.",
    "not_owner": "This record was not found in your account.",
}


def _finish(target, decision, user):
    _record(target, decision, user)
    if not decision.allowed:
        raise NotAllowed(decision, _MESSAGES.get(decision.reason, "You do not have permission for this."))
    return decision


_confirmed = contextvars.ContextVar("ai_confirmed_tool", default=None)


@contextlib.contextmanager
def confirmed_by_customer(name):
    """Opens one CONFIRMED_ONLY tool for the block. A model can ask for such a tool, but never open it."""
    token = _confirmed.set(name)
    try:
        yield
    finally:
        _confirmed.reset(token)


def tool_decision(name, user, args=None):
    if name in BLOCKED:
        return Decision(False, "blocked_tool", role_of(user))
    if name in CONFIRMED_ONLY and _confirmed.get() != name:
        return Decision(False, "not_confirmed", role_of(user), write=True)
    return _decide(TOOLS.get(name), user, args)


def authorize_tool(name, user, args=None):
    return _finish(name, tool_decision(name, user, args), user)


def api_decision(method, path, user, args=None):
    line = f"{method.upper()} {path.lstrip('/')}"
    if ".." in path or "//" in path or "?" in path:
        return Decision(False, "bad_path", role_of(user))
    rule = next((rule for pattern, rule in _PATHS if pattern.search(line)), None)
    return _decide(rule, user, args)


def authorize_api(method, path, user, params=None, body=None):
    target = f"{method.upper()} {re.sub(r'[A-Z]{2,}-[0-9-]+|[0-9]+', '#', path)}"
    decision = _finish(target, api_decision(method, path, user), user)
    # customer data leaving the store: only while a stored, approved request with this exact content is running
    from . import disclosure
    disclosure.require_approval(method, path, params, body, user, decision)
    return decision


def document_levels(user):
    """Which knowledge documents this person may read. Used inside the database query."""
    role = role_of(user)
    if role == ADMIN:
        return ("public", "customer", "admin") if has_scope(user, "reports") else ("public", "customer")
    return ("public", "customer") if role == CUSTOMER else ("public",)
