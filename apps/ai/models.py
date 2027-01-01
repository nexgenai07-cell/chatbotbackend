# PATH: apps/ai/models.py

from django.db import models
from django.conf import settings

import uuid as uuid_lib

class ChatSession(models.Model):
    CHANNEL_CHOICES = [
        ('customer', 'Customer'),
        ('admin', 'Admin'),
    ]

    user        = models.ForeignKey(
                    settings.AUTH_USER_MODEL,
                    on_delete=models.CASCADE,
                    related_name='chat_sessions',
                    null=True,
                    blank=True,
                  )
    store       = models.ForeignKey(
                    'stores.Store',
                    on_delete=models.CASCADE,
                    related_name='chat_sessions',
                  )
    session_key = models.CharField(max_length=100, unique=True)
    channel     = models.CharField(max_length=10, choices=CHANNEL_CHOICES, default='customer')
    started_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)
    is_deleted  = models.BooleanField(default=False)
    deleted_at  = models.DateTimeField(null=True, blank=True)
    title       = models.CharField(max_length=100, blank=True, default='')   # khali = pehla message
    is_pinned   = models.BooleanField(default=False)
    pinned_at   = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'chat_sessions'
        ordering = ['-started_at']

    def __str__(self):
        if self.user:
            return f'Session {self.session_key} ({self.user.email})'
        return f'Session {self.session_key} (anonymous)'


class ChatMessage(models.Model):
    SENDER_CHOICES = [
        ('user', 'User'),
        ('ai',   'AI'),
    ]

    session    = models.ForeignKey(
                   ChatSession,
                   on_delete=models.CASCADE,
                   related_name='messages',
                 )
    sender     = models.CharField(max_length=10, choices=SENDER_CHOICES)
    message    = models.TextField()
    metadata   = models.JSONField(
                   null=True,
                   blank=True,
                   help_text='Structured data: product cards, order info, cart state etc.'
                 )
    created_at = models.DateTimeField(auto_now_add=True)
    rating      = models.CharField(max_length=4, choices=[('up', 'Up'), ('down', 'Down')], null=True, blank=True)  # NEW
    rated_at    = models.DateTimeField(null=True, blank=True)   # NEW
    edited_at   = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'chat_messages'
        ordering = ['created_at']

    def __str__(self):
        return f'[{self.sender}] {self.message[:50]}'


class AuditLog(models.Model):
    store      = models.ForeignKey(
                   'stores.Store',
                   on_delete=models.CASCADE,
                   related_name='audit_logs',
                 )
    user       = models.ForeignKey(
                   settings.AUTH_USER_MODEL,
                   on_delete=models.SET_NULL,
                   related_name='audit_logs',
                   null=True,
                   blank=True,
                   help_text='Admin who performed the action'
                 )
    action     = models.CharField(
                   max_length=100,
                   help_text='e.g. create_product, update_order_status, delete_category'
                 )
    entity     = models.CharField(
                   max_length=50,
                   help_text='e.g. product, order, category, inventory'
                 )
    entity_id  = models.IntegerField(
                   null=True,
                   blank=True,
                   help_text='ID of the affected record'
                 )
    old_data   = models.JSONField(null=True, blank=True, help_text='Snapshot BEFORE change')
    new_data   = models.JSONField(null=True, blank=True, help_text='Snapshot AFTER change')
    ip_address = models.CharField(max_length=50, null=True, blank=True)
    source     = models.CharField(max_length=20, default='web')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'audit_logs'
        ordering = ['-created_at']
        indexes  = [
            models.Index(fields=['store', 'entity', 'created_at']),
            models.Index(fields=['user', 'created_at']),
        ]

    def __str__(self):
        actor = self.user.email if self.user else 'system'
        return f'{actor} → {self.action} on {self.entity}:{self.entity_id}'


ACCESS_CHOICES = [
    ('public', 'Public (everyone, also guests)'),
    ('customer', 'Logged-in customers and admins'),
    ('admin', 'Admins only'),
]


class KnowledgeDocument(models.Model):
    """A document the assistant may answer from (see apps/ai/rag/). New documents are admin-only until changed."""
    title       = models.CharField(max_length=255, help_text='e.g. "Store FAQ", "Return Policy Details"')
    # the uploaded file itself is NOT kept: this project's media storage is publicly reachable by URL
    file        = models.FileField(upload_to='knowledge_base/', blank=True, default='', editable=False)
    source_name = models.CharField(max_length=255, blank=True, default='', help_text='Original file name')
    content     = models.TextField(blank=True, default='', help_text='Extracted text')
    access_level = models.CharField(max_length=10, choices=ACCESS_CHOICES, default='admin', db_index=True)
    is_active   = models.BooleanField(default=True, help_text='Only active documents are searchable.')
    is_indexed  = models.BooleanField(default=False, editable=False)
    chunk_count = models.IntegerField(default=0, editable=False)
    version     = models.PositiveIntegerField(default=1, editable=False)
    content_hash = models.CharField(max_length=64, blank=True, default='', editable=False)
    index_error = models.CharField(max_length=300, blank=True, default='', editable=False)
    uploaded_by = models.ForeignKey(
                    settings.AUTH_USER_MODEL,
                    on_delete=models.SET_NULL,
                    null=True,
                    blank=True,
                  )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    indexed_at  = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        db_table = 'knowledge_documents'
        ordering = ['-uploaded_at']

    def __str__(self):
        status = 'indexed' if self.is_indexed else 'not indexed'
        return f'{self.title} ({status})'


class KnowledgeChunk(models.Model):
    """One section of a document. access_level is copied here so the role filter is part of the search query itself."""
    document     = models.ForeignKey(KnowledgeDocument, on_delete=models.CASCADE, related_name='chunks')
    position     = models.PositiveIntegerField()
    section      = models.CharField(max_length=255, blank=True, default='')
    text         = models.TextField()
    text_hash    = models.CharField(max_length=64)
    access_level = models.CharField(max_length=10, choices=ACCESS_CHOICES, default='admin', db_index=True)
    # the same numbers are also kept in a pgvector column ("embedding_vec") when the extension is installed
    embedding    = models.JSONField(null=True, blank=True)
    embedding_model = models.CharField(max_length=80, blank=True, default='')

    class Meta:
        db_table = 'knowledge_chunks'
        ordering = ['document_id', 'position']
        constraints = [models.UniqueConstraint(fields=['document', 'position'], name='knowledge_chunk_position_uniq')]


class AIActionRequest(models.Model):
    """
    A change the assistant prepared and a person has to accept.
      confirm    : the same admin presses Confirm (or types "confirm")
      disclosure : customer data would leave the store, so an authorised admin must approve it on the approvals screen
    """
    KINDS = [('confirm', 'Confirmation'), ('disclosure', 'External disclosure')]
    STATUSES = [(s, s) for s in ('pending', 'executing', 'approved', 'executed', 'failed', 'rejected', 'cancelled',
                                 'expired')]

    id           = models.UUIDField(primary_key=True, default=uuid_lib.uuid4, editable=False)
    kind         = models.CharField(max_length=12, choices=KINDS)
    status       = models.CharField(max_length=12, choices=STATUSES, default='pending', db_index=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='ai_requests')
    session      = models.ForeignKey(ChatSession, on_delete=models.SET_NULL, null=True, blank=True)
    action       = models.CharField(max_length=120)
    payload      = models.JSONField()
    payload_hash = models.CharField(max_length=64)
    preview      = models.JSONField(default=dict)
    recipient    = models.CharField(max_length=255, blank=True, default='')
    data_types   = models.JSONField(default=list)
    sensitivity  = models.CharField(max_length=12, blank=True, default='')
    decided_by   = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='ai_decisions')
    decided_at   = models.DateTimeField(null=True, blank=True)
    decision_method = models.CharField(max_length=20, blank=True, default='')   # second_admin / password
    decision_note = models.CharField(max_length=300, blank=True, default='')
    result       = models.CharField(max_length=500, blank=True, default='')
    created_at   = models.DateTimeField(auto_now_add=True)
    expires_at   = models.DateTimeField()
    executed_at  = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'ai_action_requests'
        ordering = ['-created_at']
        indexes = [models.Index(fields=['kind', 'status', 'created_at'])]


class AITrace(models.Model):
    """One row per chat message: what ran, what was allowed, how long, how much. Text is masked before saving."""
    trace_id    = models.CharField(max_length=32, unique=True)
    created_at  = models.DateTimeField(auto_now_add=True, db_index=True)
    session     = models.ForeignKey(ChatSession, on_delete=models.SET_NULL, null=True, blank=True)
    user        = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    role        = models.CharField(max_length=10, blank=True, default='')
    channel     = models.CharField(max_length=10, blank=True, default='')
    intent      = models.CharField(max_length=40, blank=True, default='')
    route       = models.CharField(max_length=60, blank=True, default='')
    model       = models.CharField(max_length=80, blank=True, default='')
    message     = models.CharField(max_length=300, blank=True, default='')
    reply       = models.CharField(max_length=300, blank=True, default='')
    steps       = models.JSONField(default=list)       # models and tools, with status and time
    sources     = models.JSONField(default=list)       # knowledge chunks used
    decisions   = models.JSONField(default=list)       # permission decisions
    events      = models.JSONField(default=list)       # approvals, guardrail hits
    cache_hit   = models.BooleanField(default=False)
    tokens_in   = models.PositiveIntegerField(default=0)
    tokens_out  = models.PositiveIntegerField(default=0)
    cost_usd    = models.DecimalField(max_digits=10, decimal_places=6, default=0)
    latency_ms  = models.PositiveIntegerField(default=0)
    error       = models.CharField(max_length=300, blank=True, default='')

    class Meta:
        db_table = 'ai_traces'
        ordering = ['-created_at']


class AIEvalRun(models.Model):
    """One run of the fixed evaluation set, kept so the next release can be compared with it."""
    created_at      = models.DateTimeField(auto_now_add=True)
    label           = models.CharField(max_length=80, blank=True, default='')
    mode            = models.CharField(max_length=12, default='simulated')   # simulated / live
    total           = models.PositiveIntegerField(default=0)
    passed          = models.PositiveIntegerField(default=0)
    critical_failed = models.PositiveIntegerField(default=0)
    released        = models.BooleanField(default=False, help_text='Passed the release gate')
    results         = models.JSONField(default=list)
    metrics         = models.JSONField(default=dict)

    class Meta:
        db_table = 'ai_eval_runs'
        ordering = ['-created_at']


class ChatUpload(models.Model):
    id          = models.UUIDField(primary_key=True, default=uuid_lib.uuid4, editable=False)
    file        = models.FileField(upload_to='chat_uploads/')
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'chat_uploads'