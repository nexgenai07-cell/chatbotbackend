# PATH: apps/ai/disclosure.py
"""
EXTERNAL DISCLOSURE: customer or business data leaving the store through the assistant.

Covers the outbound channels this project has: WhatsApp messages, CSV exports, changing the email address that
receives a guest's order links. (There is no outgoing free-text email API in the project.)

  1. assess()            what would leave, to whom, how sensitive. Plain code, no model.
  2. submit()            stores the exact request and notifies the admins who may approve.
  3. decide()            a logged-in admin approves on the approvals screen. Text in a chat or an email is never
                         an approval. A different admin is needed; if no other exists, the requester re-enters
                         their password.
  4. execute()           checks everything again, then runs the stored request, byte for byte.
  5. require_approval()  called by authz for EVERY direct API call: without a running approval the call is refused,
                         so no other code path can skip steps 1 to 4.
"""
import contextvars
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import authz, sensitive
from .models import AIActionRequest

logger = logging.getLogger("ai.disclosure")

_running = contextvars.ContextVar("ai_disclosure_running", default=None)
# exports without customer or money data
_PLAIN_EXPORTS = {"products", "categories", "discounts", "social_posts"}


class ApprovalRequired(authz.NotAllowed):
    pass


class DecisionError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.status = code, status


@dataclass
class Assessment:
    channel: str
    recipient: str
    types: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)

    @property
    def blocked(self):
        return sensitive.level(self.types) == sensitive.RESTRICTED


def hours():
    try:
        return max(1, int(os.getenv("AI_APPROVAL_HOURS", "24")))
    except ValueError:
        return 24


def digest(method, path, params, body):
    raw = json.dumps([method.upper(), path.strip("/"), params or {}, body or {}], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _tail(phone):
    return re.sub(r"\D", "", str(phone or ""))[-10:]


def _known_customer(phone):
    from apps.orders.models import Order
    from apps.orders.models import Customer
    tail = _tail(phone)
    return len(tail) == 10 and (Customer.objects.filter(phone__endswith=tail).exists()
                                or Order.objects.filter(contact_phone__endswith=tail).exists())


def _own_orders_only(text, phone):
    """Every order number in the text belongs to the person receiving it."""
    from apps.orders.models import Order
    numbers = {n.upper() for n in sensitive.ORDER_NO.findall(text)}
    rows = Order.objects.filter(order_number__in=numbers).select_related("customer")
    return len(rows) == len(numbers) and all(
        _tail(phone) in (_tail(o.contact_phone), _tail(getattr(o.customer, "phone", ""))) for o in rows)


def assess(method, path, params=None, body=None):
    """Assessment when approval is needed (or the content must be blocked), else None."""
    path, params, body = path.strip("/"), params or {}, body or {}
    if path == "whatsapp/send":
        text, phone = str(body.get("message") or ""), str(body.get("phone_number") or "")
        types = sensitive.detect(text)
        if "order_number" in types and _own_orders_only(text, phone):
            types.pop("order_number")
        reasons = []
        if not _known_customer(phone):
            reasons.append("The recipient is not a customer of this store")
        if types:
            reasons.append("The message contains: " + ", ".join(sorted(t.replace("_", " ") for t in types)))
        return Assessment("WhatsApp", f"+{re.sub(r'[^0-9]', '', phone)}", types, reasons) if reasons else None
    if path == "analytics/export":
        kind = str(params.get("type") or "")
        if kind in _PLAIN_EXPORTS:
            return None
        return Assessment("CSV export", "File downloaded by the requesting admin",
                          {f"{kind or 'unknown'}_records": sensitive.CONFIDENTIAL},
                          [f"The file contains {kind.removesuffix('s').replace('_', ' ') or 'store'} records"])
    if re.fullmatch(r"admin/orders/[A-Z0-9-]+/guest-email", path):
        return Assessment("Order links by email", str(body.get("email") or ""),
                          {"order_access": sensitive.CONFIDENTIAL},
                          ["The new address gets links that open the customer's order"])
    return None


def require_approval(method, path, params, body, user, decision):
    found = assess(method, path, params, body)
    if found is None:
        return
    if found.blocked:
        raise authz.NotAllowed(decision, "This contains a password, key, card or CNIC number and can not be sent.")
    running = _running.get()
    if running is not None and running == digest(method, path, params, body):
        return
    raise ApprovalRequired(decision, "This needs approval from an authorised admin first.")


# ------------------------------------------------------------------ people
def approvers(exclude=None):
    """Active admins who hold the disclosure scope."""
    from apps.users.models import User
    rows = User.objects.filter(role="admin", is_active=True, is_delete=False).order_by("id")
    return [u for u in rows if "disclosure" in _scopes(u) and u.pk != getattr(exclude, "pk", None)]


def _scopes(user):
    token = authz.channel.set("admin")
    try:
        return authz.scopes_of(user)
    finally:
        authz.channel.reset(token)


def _event(request, name, user=None, **extra):
    """Audit log + trace. The message text itself is not copied into the audit log."""
    from apps.stores.models import Store
    from .audit import log_manual_admin_action
    from .multi_agent import observe
    observe.event("approval", name, request_id=str(request.id))
    log_manual_admin_action(
        store=(request.session.store if request.session_id else None) or Store.objects.first(),
        user=user or request.requested_by, action=f"disclosure_{name}", entity="ai_disclosure",
        new_data={"request_id": str(request.id), "channel": request.action, "recipient": request.recipient,
                  "data_types": request.data_types, "status": request.status, **extra})


def _notify(users, title, message):
    from apps.notifications.utils import create_notification
    for user in users:
        try:
            create_notification(user=user, title=title, message=message, notification_type="system")
        except Exception:
            logger.exception("approval notification failed")


# ------------------------------------------------------------------ steps
def submit(user, session, method, path, params, body, summary):
    """Stores a request. Returns it. Raises NotAllowed when the requester may not even ask."""
    decision = authz.api_decision(method, path, user)
    if not decision.allowed:
        raise authz.NotAllowed(decision)
    found = assess(method, path, params, body)
    if found is None or found.blocked:
        raise authz.NotAllowed(decision, "This can not be sent for approval.")
    others = approvers(exclude=user)
    request = AIActionRequest.objects.create(
        kind="disclosure", requested_by=user, session=session, action=found.channel,
        payload={"method": method, "path": path, "params": params, "body": body},
        payload_hash=digest(method, path, params, body),
        preview={"summary": summary, "reasons": found.reasons},
        recipient=found.recipient, data_types=sorted(found.types), sensitivity=sensitive.CONFIDENTIAL,
        expires_at=timezone.now() + timedelta(hours=hours()))
    _event(request, "requested", user)
    _notify(others or [user], "Approval needed",
            f"{user.name} asked to send data outside the store ({found.channel}). Review it under AI Assistant > Approvals.")
    return request


def expire_old():
    AIActionRequest.objects.filter(kind="disclosure", status="pending", expires_at__lte=timezone.now()).update(
        status="expired")


def decide(request_id, approver, approve, password="", note=""):
    """Approve or reject. Returns the request. Raises DecisionError."""
    if authz.role_of(approver) != authz.ADMIN or "disclosure" not in _scopes(approver):
        raise DecisionError("NO_PERMISSION", "You may not decide disclosure requests.", 403)
    expire_old()
    with transaction.atomic():
        request = (AIActionRequest.objects.select_for_update(of=("self",)).select_related("requested_by", "session")
                   .filter(pk=request_id, kind="disclosure").first())
        if request is None:
            raise DecisionError("NOT_FOUND", "Request not found.", 404)
        if request.status != "pending":
            raise DecisionError("NOT_PENDING", f"This request is already {request.status}.", 409)
        own = request.requested_by_id == approver.pk
        method = "second_admin"
        if approve and own:
            if approvers(exclude=approver):
                raise DecisionError("SECOND_ADMIN_REQUIRED", "A different admin has to approve your own request.", 403)
            if not approver.has_usable_password():
                raise DecisionError("NO_PASSWORD", "Set an account password first, then approve.", 403)
            if not approver.check_password(password or ""):
                raise DecisionError("WRONG_PASSWORD", "Enter your current password to approve your own request.", 403)
            method = "password"
        request.status = "approved" if approve else ("cancelled" if own else "rejected")
        request.decided_by, request.decided_at = approver, timezone.now()
        request.decision_method, request.decision_note = method if approve else "", str(note or "")[:300]
        request.save()
    _event(request, "approved" if approve else request.status, approver, method=request.decision_method)
    if not approve and not own:
        _notify([request.requested_by], "Request rejected", f"Your {request.action} request was not approved.")
    return request


def execute(request_id):
    """
    Runs an approved request once, as the person who asked. Returns (request, data).
    Everything is checked again, because time has passed since the approval.
    """
    from .multi_agent.direct_api import call
    from .multi_agent.privacy import public_error
    request = AIActionRequest.objects.select_related("requested_by", "session", "decided_by").get(pk=request_id)
    payload = request.payload
    parts = (payload["method"], payload["path"], payload["params"], payload["body"])

    def stop(reason):
        AIActionRequest.objects.filter(pk=request.pk).update(status="failed", result=reason[:500])
        request.status, request.result = "failed", reason
        _event(request, "stopped", request.decided_by, reason=reason)
        return request, None

    # exactly one caller gets past this line
    if not AIActionRequest.objects.filter(pk=request.pk, status="approved").update(status="executing"):
        raise DecisionError("NOT_APPROVED", "This request is not waiting to run.", 409)
    if request.expires_at <= timezone.now():
        return stop("The approval has expired")
    if digest(*parts) != request.payload_hash:
        return stop("The content changed after it was approved")
    found = assess(*parts)
    if found is not None and (found.blocked or sorted(found.types) != request.data_types
                              or found.recipient != request.recipient):
        return stop("The recipient or the data is no longer the same as when it was requested")
    if "disclosure" not in _scopes(request.requested_by) or request.decided_by is None \
            or "disclosure" not in _scopes(request.decided_by):
        return stop("A person involved no longer has permission")

    running, chat = _running.set(request.payload_hash), authz.channel.set("admin")
    try:
        data = call(parts[0], parts[1], request.requested_by, params=parts[2], body=parts[3])
    except Exception as exc:
        logger.warning("[disclosure] %s failed: %s", request.id, type(exc).__name__)
        return stop(public_error(exc))
    finally:
        _running.reset(running)
        authz.channel.reset(chat)
    AIActionRequest.objects.filter(pk=request.pk).update(status="executed", executed_at=timezone.now(), result="Sent")
    request.status = "executed"
    _event(request, "executed", request.requested_by)
    return request, data
