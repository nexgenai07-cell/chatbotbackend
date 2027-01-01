# PATH: apps/ai/admin.py

from django.contrib import admin
from django.contrib import messages
from .models import (
    ChatSession, ChatMessage, AuditLog, AIActionRequest, AIEvalRun, AITrace, KnowledgeDocument,
)


class ChatMessageInline(admin.TabularInline):
    model = ChatMessage
    extra = 0
    readonly_fields = ['sender', 'message', 'metadata', 'created_at']
    can_delete = False


@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = ['id', 'session_key', 'user', 'store', 'started_at', 'updated_at']
    search_fields = ['session_key', 'user__email']
    list_filter = ['store']
    inlines = [ChatMessageInline]


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ['id', 'session', 'sender', 'short_message', 'created_at']
    list_filter = ['sender']
    search_fields = ['message']

    def short_message(self, obj):
        return obj.message[:50]
    short_message.short_description = 'Message'


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ['id', 'user', 'action', 'entity', 'entity_id', 'source', 'created_at']
    list_filter = ['action', 'entity', 'source']
    search_fields = ['action', 'entity']


class ReadOnlyAdmin(admin.ModelAdmin):
    """History that nobody edits by hand. Approvals are decided on the approvals screen only."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AIActionRequest)
class AIActionRequestAdmin(ReadOnlyAdmin):
    list_display = ['id', 'kind', 'status', 'action', 'requested_by', 'decided_by', 'created_at']
    list_filter = ['kind', 'status']


@admin.register(AITrace)
class AITraceAdmin(ReadOnlyAdmin):
    list_display = ['trace_id', 'created_at', 'role', 'intent', 'route', 'model', 'latency_ms', 'cost_usd', 'error']
    list_filter = ['role', 'channel', 'intent', 'route']
    search_fields = ['trace_id', 'message']


@admin.register(AIEvalRun)
class AIEvalRunAdmin(ReadOnlyAdmin):
    list_display = ['created_at', 'label', 'mode', 'passed', 'total', 'critical_failed', 'released']


@admin.register(KnowledgeDocument)
class KnowledgeDocumentAdmin(ReadOnlyAdmin):
    list_display = ['title', 'access_level', 'is_active', 'is_indexed', 'chunk_count', 'version', 'indexed_at']
