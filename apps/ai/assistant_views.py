# PATH: apps/ai/assistant_views.py
"""
REST endpoints behind the assistant's admin screen (under /api/v1/chat/):

  admin/action/<uuid>/confirm|cancel/       Confirm / Cancel buttons in the admin chat
  admin/approvals/                          requests to send data outside the store
  admin/approvals/<uuid>/approve|reject/    decision by an authorised admin
  admin/approvals/<uuid>/download/          the approved CSV, once, for the person who asked
  admin/knowledge/ ...                      documents the assistant answers from
  admin/monitoring/                         usage, speed, cost, errors, permission refusals, evaluations
  knowledge/search/                         document search for the caller's own access level

Every admin endpoint needs the admin role AND the matching scope from authz.SCOPES.
"""
from datetime import timedelta

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db.models import Avg, Count, Q, Sum
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.users.permissions import IsAdmin
from core.pagination import StandardResultsPagination

from . import actions, authz, disclosure
from .audit import log_manual_admin_action
from .mixins import ChatAuthErrorMixin
from .models import ACCESS_CHOICES, AIActionRequest, AIEvalRun, AITrace, ChatMessage, KnowledgeDocument
from .throttles import ChatAnonRateThrottle, ChatUserRateThrottle


class HasScope(permissions.BasePermission):
    message = "Your admin account does not have permission for this area."

    def has_permission(self, request, view):
        return authz.has_scope(request.user, view.scope)


class AdminAssistantView(ChatAuthErrorMixin, APIView):
    scope = "*"
    permission_classes = [permissions.IsAuthenticated, IsAdmin, HasScope]
    throttle_classes = [ChatUserRateThrottle]


def _error(message, code, http):
    return Response({"error": message, "code": code}, status=http)


def _push(session, message):
    """Show an AI message in the open admin chat (all tabs)."""
    if session is None:
        return
    try:
        async_to_sync(get_channel_layer().group_send)(f"admin_chat_{session.session_key}", {
            "type": "chat.push", "payload": {
                "type": "message", "sender": "ai", "message": message.message, "message_id": message.id,
                "metadata": message.metadata, "suggestions": [], "requires_confirmation": False}})
    except Exception:       # the message is saved; it appears when the chat is opened again
        pass


# ------------------------------------------------------------------ confirm / cancel buttons
class ActionResolveView(AdminAssistantView):
    confirm = True

    def post(self, request, action_id):
        try:
            row, messages = actions.resolve(action_id, request.user, self.confirm)
        except actions.ActionError as exc:
            return _error(str(exc), exc.code, exc.status)
        _push(row.session, messages[1])
        return Response({"status": row.status, "message": messages[1].message, "message_id": messages[1].id})


# ------------------------------------------------------------------ approvals
def _approval(row, user):
    sole = row.requested_by_id == user.pk and not disclosure.approvers(exclude=user)
    return {
        "id": str(row.id), "status": row.status, "channel": row.action, "recipient": row.recipient,
        "requested_by": {"id": row.requested_by_id, "name": row.requested_by.name},
        "summary": row.preview.get("summary", ""), "reasons": row.preview.get("reasons", []),
        "data_types": row.data_types, "created_at": row.created_at, "expires_at": row.expires_at,
        "decided_by": row.decided_by.name if row.decided_by else None, "decided_at": row.decided_at,
        "decision_method": row.decision_method, "decision_note": row.decision_note, "result": row.result,
        "is_own": row.requested_by_id == user.pk,
        "needs_password": sole,
        "can_approve": row.status == "pending" and (row.requested_by_id != user.pk or sole),
        "can_download": (row.status == "approved" and row.requested_by_id == user.pk
                         and row.payload.get("path", "").strip("/") == "analytics/export"),
    }


class ApprovalListView(AdminAssistantView):
    scope = "disclosure"

    def get(self, request):
        disclosure.expire_old()
        rows = AIActionRequest.objects.filter(kind="disclosure").select_related("requested_by", "decided_by")
        if request.query_params.get("status") in dict(AIActionRequest.STATUSES):
            rows = rows.filter(status=request.query_params["status"])
        pages = StandardResultsPagination()
        page = pages.paginate_queryset(rows, request, view=self)
        return pages.get_paginated_response([_approval(r, request.user) for r in page])


class ApprovalDecisionView(AdminAssistantView):
    scope = "disclosure"
    approve = True

    def post(self, request, request_id):
        try:
            row = disclosure.decide(request_id, request.user, self.approve, request.data.get("password", ""),
                                    request.data.get("note", ""))
            is_file = row.payload["path"].strip("/") == "analytics/export"
            if self.approve and not is_file:
                row, _ = disclosure.execute(row.id)
        except disclosure.DecisionError as exc:
            return _error(str(exc), exc.code, exc.status)
        text = {
            "approved": "Request approved. The file is ready under AI Assistant > Approvals.",
            "executed": f"Request approved and sent ({row.action} to {row.recipient}).",
            "failed": f"Request was approved but not sent: {row.result}",
            "rejected": "Request rejected. Nothing was sent.",
            "cancelled": "Request cancelled. Nothing was sent.",
        }[row.status]
        if row.session:
            _push(row.session, ChatMessage.objects.create(session=row.session, sender="ai", message=text))
        row.refresh_from_db()
        return Response({**_approval(row, request.user), "message": text})


class ApprovalDownloadView(AdminAssistantView):
    scope = "disclosure"

    def post(self, request, request_id):
        row = AIActionRequest.objects.filter(pk=request_id, kind="disclosure", requested_by=request.user).first()
        if row is None or row.payload.get("path", "").strip("/") != "analytics/export":
            return _error("Request not found.", "NOT_FOUND", 404)
        try:
            row, data = disclosure.execute(row.id)
        except disclosure.DecisionError as exc:
            return _error(str(exc), exc.code, exc.status)
        if row.status != "executed":
            return _error(row.result, "FAILED", 409)
        content = data if isinstance(data, str) else ""
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{row.payload["params"].get("type", "export")}_export.csv"'
        response["Cache-Control"] = "no-store"
        return response


# ------------------------------------------------------------------ documents
def _document(row, content=False):
    out = {"id": row.id, "title": row.title, "access_level": row.access_level, "is_active": row.is_active,
           "is_indexed": row.is_indexed, "sections": row.chunk_count, "version": row.version,
           "source_name": row.source_name, "note": row.index_error, "uploaded_at": row.uploaded_at,
           "indexed_at": row.indexed_at}
    return {**out, "content": row.content} if content else out


def _log(request, action, row):
    from apps.stores.models import Store
    log_manual_admin_action(store=Store.objects.first(), user=request.user, action=action, entity="ai_document",
                            entity_id=row.id, new_data={"title": row.title, "access_level": row.access_level,
                                                        "version": row.version}, request=request)


class KnowledgeListView(AdminAssistantView):
    scope = "store"
    parser_classes = [MultiPartParser, JSONParser]

    def get(self, request):
        rows = KnowledgeDocument.objects.defer("content")
        return Response({"results": [_document(r) for r in rows],
                         "access_levels": [{"value": v, "label": n} for v, n in ACCESS_CHOICES]})

    def post(self, request):
        """New document, or a new version when the title already exists. Without access_level it is admin-only."""
        from .rag import extract, index
        file, title = request.FILES.get("file"), str(request.data.get("title") or "").strip()[:255]
        existing = KnowledgeDocument.objects.filter(title__iexact=title).first() if title else None
        level = request.data.get("access_level") or (existing.access_level if existing else "admin")
        if file is None:
            return _error("Choose a file.", "NO_FILE", 400)
        if level not in dict(ACCESS_CHOICES):
            return _error("Unknown access level.", "BAD_LEVEL", 400)
        if file.size > extract.MAX_BYTES:
            return _error("The file is larger than 15 MB.", "TOO_LARGE", 413)
        try:
            text = extract.text_of(file.name, file.read())
            row, result = index.save_text(title or file.name.rsplit(".", 1)[0], text, level, file.name, request.user)
        except ValueError as exc:
            return _error(str(exc), "UNREADABLE", 400)
        _log(request, "upload_document", row)
        row.refresh_from_db()
        return Response({**_document(row), "result": result}, status=status.HTTP_201_CREATED)


class KnowledgeDetailView(AdminAssistantView):
    scope = "store"

    def _row(self, pk):
        return KnowledgeDocument.objects.filter(pk=pk).first()

    def get(self, request, pk):
        row = self._row(pk)
        return Response(_document(row, content=True)) if row else _error("Document not found.", "NOT_FOUND", 404)

    def patch(self, request, pk):
        from .rag import index
        row = self._row(pk)
        if row is None:
            return _error("Document not found.", "NOT_FOUND", 404)
        level = request.data.get("access_level", row.access_level)
        if level not in dict(ACCESS_CHOICES):
            return _error("Unknown access level.", "BAD_LEVEL", 400)
        row.access_level = level
        if "is_active" in request.data:
            row.is_active = request.data["is_active"] in (True, "true", "1", 1)
        row.save(update_fields=["access_level", "is_active"])
        index.index_document(row)
        index.changed()
        _log(request, "update_document", row)
        row.refresh_from_db()
        return Response(_document(row))

    def delete(self, request, pk):
        from .rag import index
        row = self._row(pk)
        if row is None:
            return _error("Document not found.", "NOT_FOUND", 404)
        _log(request, "delete_document", row)
        row.delete()
        index.changed()
        return Response(status=status.HTTP_204_NO_CONTENT)


class KnowledgeReindexView(AdminAssistantView):
    scope = "store"

    def post(self, request, pk):
        from .rag import index
        row = KnowledgeDocument.objects.filter(pk=pk).first()
        if row is None:
            return _error("Document not found.", "NOT_FOUND", 404)
        try:
            index.index_document(row, force=True)
        except ValueError as exc:
            return _error(str(exc), "UNREADABLE", 400)
        _log(request, "reindex_document", row)
        row.refresh_from_db()
        return Response(_document(row))


class KnowledgeSearchView(ChatAuthErrorMixin, APIView):
    """GET ?q=... Used by the MCP tool search_knowledge_base. The level comes from the login, not from a parameter."""
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ChatUserRateThrottle, ChatAnonRateThrottle]

    def get(self, request):
        from .rag.search import search
        question = str(request.query_params.get("q") or "").strip()[:500]
        if not question:
            return _error("Write a question in 'q'.", "NO_QUESTION", 400)
        hits = search(question, request.user, 5)
        return Response({"results": [{"title": h.title, "section": h.section, "text": h.text, "updated": h.updated}
                                     for h in hits]})


# ------------------------------------------------------------------ monitoring
def _percentile(values, part):
    return values[min(len(values) - 1, int(len(values) * part))] if values else 0


class MonitoringView(AdminAssistantView):
    scope = "store"

    def get(self, request):
        try:
            days = max(1, min(int(request.query_params.get("days", 7)), 90))
        except ValueError:
            days = 7
        rows = AITrace.objects.filter(created_at__gte=timezone.now() - timedelta(days=days))
        totals = rows.aggregate(messages=Count("id"), errors=Count("id", filter=~Q(error="")), cost=Sum("cost_usd"),
                                tokens_in=Sum("tokens_in"), tokens_out=Sum("tokens_out"), average=Avg("latency_ms"),
                                cached=Count("id", filter=Q(cache_hit=True)))
        times = sorted(rows.values_list("latency_ms", flat=True)[:20000])
        refused = {}
        for decisions in rows.exclude(decisions=[]).values_list("decisions", flat=True)[:20000]:
            for d in decisions:
                if not d.get("allowed"):
                    name = f"{d.get('role')}: {d.get('reason')}"
                    refused[name] = refused.get(name, 0) + 1

        def group(field):
            return list(rows.exclude(**{field: ""}).values(field).annotate(
                messages=Count("id"), average_ms=Avg("latency_ms"), cost=Sum("cost_usd")).order_by("-messages")[:12])

        problems = rows.filter(~Q(error="") | Q(route__in=["help", "none"])).order_by("-created_at")[:20]
        run = AIEvalRun.objects.first()
        return Response({
            "days": days,
            "totals": {**totals, "cost": totals["cost"] or 0, "tokens_in": totals["tokens_in"] or 0,
                       "tokens_out": totals["tokens_out"] or 0, "average": round(totals["average"] or 0),
                       "median_ms": _percentile(times, 0.5), "p95_ms": _percentile(times, 0.95)},
            "by_role": group("role"), "by_intent": group("intent"), "by_route": group("route"), "by_model": group("model"),
            "refused": [{"name": k, "count": v} for k, v in sorted(refused.items(), key=lambda p: -p[1])],
            "problems": [{"trace_id": t.trace_id, "created_at": t.created_at, "role": t.role, "route": t.route,
                          "message": t.message, "error": t.error, "latency_ms": t.latency_ms} for t in problems],
            "last_evaluation": run and {"created_at": run.created_at, "label": run.label, "mode": run.mode,
                                        "total": run.total, "passed": run.passed, "released": run.released,
                                        "critical_failed": run.critical_failed,
                                        "failed": [r for r in run.results if not r.get("ok")]},
        })
