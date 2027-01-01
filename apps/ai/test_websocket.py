# PATH: apps/ai/test_websocket.py
"""The real sockets, from connect to answer."""
import os
from unittest import mock

from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase, override_settings
from rest_framework_simplejwt.tokens import AccessToken

from apps.ai.evals.runner import SIMULATED_ENV
from apps.ai.evals.sandbox import SETTINGS
from apps.ai.evals.simulated import Simulated
from apps.ai.models import ChatSession
from apps.ai.multi_agent import ai_client
from apps.stores.models import Store
from apps.users.models import User


@override_settings(**SETTINGS)
class SocketTests(TransactionTestCase):
    def setUp(self):
        self.store = Store.objects.create(name="S", subdomain="s")
        self.alice, self.bob, self.admin, self.second = (
            User.objects.create_user(email=f"{n}@ws.test", password="x", name=n, role=r) for n, r in (
                ("alice", "customer"), ("bob", "customer"), ("admin", "admin"), ("second", "admin")))
        simulated = Simulated()
        for patch in (mock.patch.dict(os.environ, {**SIMULATED_ENV, "AI_CHUNK_DELAY": "0"}), mock.patch.object(
                ai_client._Completions, "_create", lambda _, **kw: simulated(_, **kw))):
            patch.start()
            self.addCleanup(patch.stop)

    def _session(self, user, channel):
        return ChatSession.objects.create(store=self.store, user=user, session_key=f"key-{channel}-{user and user.pk}", channel=channel)

    def _open(self, path, user, say=None):
        """("refused", code) or ("open", frames of the answer)."""
        from core.asgi import application

        async def run():
            token = f"?token={AccessToken.for_user(user)}" if user else ""
            socket = WebsocketCommunicator(application, path + token)
            await socket.connect()
            first = await socket.receive_output(timeout=5)
            if first["type"] == "websocket.close":
                return "refused", first["code"]
            frames = []
            if say:
                await socket.send_json_to({"message": say})
                while True:
                    frame = await socket.receive_json_from(timeout=10)
                    frames.append(frame)
                    if frame.get("done") or frame["type"] in ("message", "error"):
                        break
            await socket.disconnect()
            return "open", frames
        return async_to_sync(run)()

    def test_customer_chat_belongs_to_its_account(self):
        path = f"/ws/chat/{self._session(self.alice, 'customer').session_key}/"
        self.assertEqual(self._open(path, None), ("refused", 4401))
        self.assertEqual(self._open(path, self.bob), ("refused", 4403))
        state, frames = self._open(path, self.alice, "hello")
        self.assertEqual((state, frames[0]["type"], frames[-1]["done"]), ("open", "message_start", True))
        self.assertTrue(frames[-1]["message_id"])

    def test_admin_chat_needs_its_admin(self):
        key = self._session(self.admin, "admin").session_key
        path = f"/ws/admin-chat/{key}/"
        self.assertEqual(self._open(path, None), ("refused", 4401))
        for user in (self.alice, self.second):
            self.assertEqual(self._open(path, user), ("refused", 4403))
        self.assertEqual(self._open(f"/ws/chat/{key}/", self.admin), ("refused", 4404))
        self.assertEqual(self._open(path, self.admin, "hello")[0], "open")

    def test_guest_chat(self):
        self.assertEqual(self._open("/ws/chat/new-guest-key-123/", None, "hello")[0], "open")
