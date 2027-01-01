# PATH: apps/ai/urls.py

from django.urls import path

from . import assistant_views
from .views import (
    StartChatSessionView,
    ChatSessionHistoryView,
    ClearChatSessionView,
    AuditLogListView,
    AuditLogEntityListView,
    AuditLogUserListView,
)
from .admin_views import StartAdminChatSessionView
from .session_views import ChatSessionListView, AdminChatSessionListView, DeleteChatSessionView
from .upload_views import ChatUploadView
from .feedback_views import MessageFeedbackView
from .title_views import ChatSessionTitleView

urlpatterns = [
    # Customer chat — session lifecycle
    path('session/start/', StartChatSessionView.as_view(), name='chat-session-start'),
    path('sessions/', ChatSessionListView.as_view(), name='chat-session-list'),
    path('session/<str:session_key>/history/', ChatSessionHistoryView.as_view(), name='chat-session-history'),
    path('session/<str:session_key>/clear/', ClearChatSessionView.as_view(), name='chat-session-clear'),
    path('session/<str:session_key>/title/', ChatSessionTitleView.as_view(), name='chat-session-title'),
    path('session/<str:session_key>/', DeleteChatSessionView.as_view(), name='chat-session-delete'),

    # Admin chat — session lifecycle
    path('admin/session/start/', StartAdminChatSessionView.as_view(), name='admin-chat-session-start'),
    path('admin/sessions/', AdminChatSessionListView.as_view(), name='admin-chat-session-list'),

    # Admin — structured confirm/cancel (Requirement 5)
    path('admin/action/<uuid:action_id>/confirm/', assistant_views.ActionResolveView.as_view(), name='ai-action-confirm'),
    path('admin/action/<uuid:action_id>/cancel/', assistant_views.ActionResolveView.as_view(confirm=False), name='ai-action-cancel'),

    # Admin — approval before data leaves the store
    path('admin/approvals/', assistant_views.ApprovalListView.as_view(), name='ai-approvals'),
    path('admin/approvals/<uuid:request_id>/approve/', assistant_views.ApprovalDecisionView.as_view(), name='ai-approve'),
    path('admin/approvals/<uuid:request_id>/reject/', assistant_views.ApprovalDecisionView.as_view(approve=False), name='ai-reject'),
    path('admin/approvals/<uuid:request_id>/download/', assistant_views.ApprovalDownloadView.as_view(), name='ai-download'),

    # Documents the assistant answers from
    path('admin/knowledge/', assistant_views.KnowledgeListView.as_view(), name='ai-knowledge'),
    path('admin/knowledge/<int:pk>/', assistant_views.KnowledgeDetailView.as_view(), name='ai-knowledge-detail'),
    path('admin/knowledge/<int:pk>/reindex/', assistant_views.KnowledgeReindexView.as_view(), name='ai-knowledge-reindex'),
    path('knowledge/search/', assistant_views.KnowledgeSearchView.as_view(), name='ai-knowledge-search'),

    # Admin — usage, speed, cost, errors, evaluations
    path('admin/monitoring/', assistant_views.MonitoringView.as_view(), name='ai-monitoring'),

    # File upload (Requirement 8)
    path('upload/', ChatUploadView.as_view(), name='chat-upload'),

    # Message feedback (Requirement 9)
    path('message/<int:message_id>/feedback/', MessageFeedbackView.as_view(), name='chat-message-feedback'),
]

audit_log_urlpatterns = [
    path('entities/', AuditLogEntityListView.as_view(), name='audit-log-entities'),
    path('users/', AuditLogUserListView.as_view(), name='audit-log-users'),
    path('', AuditLogListView.as_view(), name='audit-log-list'),
]