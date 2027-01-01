# PATH: apps/ai/evals/sandbox.py
"""
The place the evaluation runs in: throwaway data, a memory cache, no e-mail and no outside HTTP. The tools still make their
normal REST calls; those are answered by this project's own views (login, permissions, ownership checks included)
instead of by a separate web server.
"""
import json
import threading
from contextlib import contextmanager
from unittest import mock
from urllib.parse import urlencode

import requests
from django.db import connections, transaction
from django.test import Client, override_settings

SETTINGS = {
    "CACHES": {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "ai-evals"}},
    "CHANNEL_LAYERS": {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
    "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
    "PASSWORD_HASHERS": ["django.contrib.auth.hashers.MD5PasswordHasher"],
    "ALLOWED_HOSTS": ["*"], "SECURE_SSL_REDIRECT": False,
}


class _Answer:
    """The part of requests.Response that the tools use."""

    def __init__(self, response):
        self.status_code, self.ok = response.status_code, response.status_code < 400
        self.text = response.content.decode("utf-8", "replace") if not response.streaming else b"".join(
            response.streaming_content).decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)


def _internal(method, url, params=None, json=None, data=None, files=None, headers=None, timeout=None):
    path = "/" + url.split("://", 1)[-1].split("/", 1)[1]
    if params:
        path += "?" + urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
    headers = dict(headers or {})
    main, box = _shared["connection"], {}

    def work():      # its own thread: views may not run inside the event loop of the MCP call
        connections["default"] = main
        try:
            client = Client(raise_request_exception=False)
            extra = {"HTTP_" + k.upper().replace("-", "_"): v for k, v in headers.items()}
            if files:
                body = {**(data or {}), **{k: v[1] for k, v in files.items()}}
                box["answer"] = _Answer(getattr(client, method.lower())(path, body, **extra))
            else:
                import json as _json
                box["answer"] = _Answer(client.generic(method, path, _json.dumps(json) if json is not None else "",
                                                       content_type="application/json", **extra))
        except BaseException as exc:
            box["error"] = exc

    main.inc_thread_sharing()
    try:
        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
    finally:
        main.dec_thread_sharing()
    if "error" in box:
        raise box["error"]
    return box["answer"]


_shared = {}      # tools run in worker threads: they must use the connection that holds the open transaction
_real_send = requests.Session.send
_MODEL_HOSTS = ("generativelanguage.googleapis.com",)      # document search by meaning, only with --live


def _send(self, request, **kwargs):
    if request.url.split("/")[2] in _MODEL_HOSTS:
        return _real_send(self, request, **kwargs)
    raise requests.ConnectionError("outside HTTP is off during the evaluation")


def _whatsapp(phone_number, message):
    """Stands in for the WhatsApp service: only writes down that a message would have gone out."""
    from apps.stores.models import Store
    from apps.whatsapp.models import WhatsAppLog
    WhatsAppLog.objects.create(store=Store.objects.first(), phone_number=phone_number, direction="outbound", message=message)
    return True, None


@contextmanager
def sandbox():
    from apps.ai.multi_agent import tool_runner
    tool_runner._load()
    _shared["connection"] = connections["default"]
    from common import api_client
    with override_settings(**SETTINGS), mock.patch.object(api_client._session, "request", _internal), \
            mock.patch.object(requests.Session, "send", _send), mock.patch("apps.notifications.live_events._executor"), \
            mock.patch("apps.whatsapp.views.send_whatsapp_message", _whatsapp), \
            mock.patch("apps.orders.views.threading"), mock.patch("core.background._pool"):
        yield


@contextmanager
def undone():
    """Whatever happens inside is rolled back."""
    with transaction.atomic():
        point = transaction.savepoint()
        try:
            yield
        finally:
            transaction.savepoint_rollback(point)
