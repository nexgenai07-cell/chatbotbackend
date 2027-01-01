# PATH: apps/ai/debug_middleware.py
"""
Logs how long a WebSocket stayed open and any crash inside it.
The path holds the chat session key, so only the route name ("chat", "admin-chat") is ever logged.
"""
import logging
import time

logger = logging.getLogger("ai.websocket")


def _route(path):
    parts = [p for p in (path or "").split("/") if p]
    return parts[1] if len(parts) > 1 and parts[0] == "ws" else "unknown"


class WebSocketDebugMiddleware:
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'websocket':
            return await self.inner(scope, receive, send)
        route, started = _route(scope.get('path')), time.monotonic()
        try:
            result = await self.inner(scope, receive, send)
            logger.info("websocket %s closed after %.2fs", route, time.monotonic() - started)
            return result
        except Exception:
            logger.exception("websocket %s crashed after %.2fs", route, time.monotonic() - started)
            raise
