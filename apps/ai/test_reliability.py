# PATH: apps/ai/test_reliability.py
"""Redis outage, refused model keys, private links, and what waits for a confirmation."""
from unittest import mock

import httpx
import openai
import redis
from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from apps.ai import authz, chat_turns
from apps.ai.models import ChatMessage, ChatSession
from apps.ai.multi_agent import ai_client, greetings, router, tool_runner, turn
from apps.stores.models import Store
from core.resilience import SafeChannelLayer, SafeRedisCache

NO_REDIS = "redis://127.0.0.1:1/0"      # nothing listens there
MEMORY = override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "reliability"}})


class RedisOutageTests(SimpleTestCase):
    def test_cache_goes_on_without_redis(self):
        store = SafeRedisCache(NO_REDIS, {})
        store.set("a", 1, 60)
        self.assertEqual(store.get("a"), 1)
        self.assertTrue(store.delete("a"))
        self.assertFalse(store.delete("a"))        # a "confirm" can still run only once
        self.assertEqual(store.get("a", "none"), "none")

    def test_live_messages_go_on_without_redis(self):
        layer = SafeChannelLayer(hosts=[NO_REDIS])

        async def talk():
            channel = await layer.new_channel()
            await layer.group_add("room", channel)
            await layer.group_send("room", {"type": "hello"})
            return await layer.receive(channel)
        self.assertEqual(async_to_sync(talk)()["type"], "hello")

    def test_quota_error_is_not_raised(self):
        store = SafeRedisCache(NO_REDIS, {})
        with mock.patch("django.core.cache.backends.redis.RedisCacheClient.get",
                        side_effect=redis.ResponseError("max requests limit exceeded")):
            self.assertIsNone(store.get("x"))


@MEMORY
class RefusedKeyTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        ai_client._bad.clear()

    tearDown = setUp

    def test_refused_key_is_not_tried_again(self):
        env = {"GEMINI_API_KEYS": "key-one,key-two", "GEMINI_API_KEY": ""}
        used = []

        class Sdk:
            def __init__(self, key):
                self.chat = mock.Mock()
                self.chat.completions.create.side_effect = lambda **kw: self._create(key)

            def with_options(self, **kw):
                return self

            @staticmethod
            def _create(key):
                used.append(key)
                if key == "key-one":
                    raise openai.AuthenticationError("no", response=httpx.Response(401, request=httpx.Request("POST", "http://x")), body=None)
                return "answer"
        with mock.patch.dict("os.environ", env), mock.patch.object(ai_client, "_sdk", lambda url, key: Sdk(key)), \
                router.turn(text="hello"):
            for _ in range(4):
                ai_client.client.chat.completions.create(model="gemini-x", messages=[])
        self.assertLessEqual(used.count("key-one"), 1)
        self.assertEqual(used.count("key-two"), 4)


class GreetingTests(SimpleTestCase):
    def test_spellings(self):
        for text in ("Hi", "hello", "HELLO!", "hey there", "Assalamualaikum", "assalam o alaikum", "Assalam-o-Alaikum", "asalamualikum", "salam",
                     "AOA", "السلام علیکم", "السلام عليكم", "سلام"):
            self.assertTrue(greetings.is_greeting(text), text)

    def test_not_a_greeting(self):
        for text in ("hi, show shoes", "high heels", "hello kitty bag", "salam ke baad order karna hai", "his shirt"):
            self.assertFalse(greetings.is_greeting(text), text)


class ConfirmedOnlyTests(TestCase):
    def test_checkout_tools_need_a_confirmation(self):
        for name in ("checkout_order", "guest_checkout_order"):
            with self.assertRaises(tool_runner.ToolDenied):
                tool_runner.run_tool(name, {"data": {}, "session_key": "x"} if name.startswith("guest") else {"data": {}})
            self.assertIn(name, authz.CONFIRMED_ONLY)


class PrivateLinkTests(TestCase):
    def test_link_is_sent_but_not_stored(self):
        session = ChatSession.objects.create(store=Store.objects.first() or Store.objects.create(name="S", subdomain="s", phone="0300"),
                                             session_key="k1")
        row = chat_turns.prepare_new(session, {"message": "confirm"})
        turn.start("")
        turn.add_link("Order", "https://shop.test/order/secret-token")
        sent = turn.metadata(None)
        self.assertIn("secret-token", str(sent))
        saved = chat_turns.commit(row, "Done", sent)
        message = ChatMessage.objects.filter(session=session, sender="ai").last()
        self.assertNotIn("secret-token", str(message.metadata) + message.message)
        self.assertTrue(saved)


@MEMORY
class FollowUpQuestionTests(TestCase):
    """The assistant asks for a missing detail; the short answer must be understood together with the first message."""

    def test_answer_is_joined_with_the_request(self):
        from apps.ai.multi_agent import extended
        from apps.users.models import User
        cache.clear()
        admin = User.objects.create_user(email="a@reliability.test", password="x", name="A", role="admin")
        seen = []

        def model(messages, tools):
            seen.append(messages[-1]["content"])
            return mock.Mock(tool_calls=None, content="Which order number?" if len(seen) == 1 else "NONE")
        with mock.patch.object(extended, "_ask_model", model):
            text, _, chips = extended.handle("update the status of an order to shipped", admin, "s1", "admin")
            self.assertEqual((text, chips), ("Which order number?", ["cancel"]))
            extended.handle("ORD-2026-90001", admin, "s1", "admin")
        self.assertIn("status of an order to shipped", seen[1])
        self.assertIn("ORD-2026-90001", seen[1])


class PhotoErrorTests(SimpleTestCase):
    def test_a_photo_that_failed_is_reported(self):
        from apps.ai.multi_agent.direct_actions import _failures
        self.assertIn("could not be uploaded", _failures({"id": 1, "image_errors": "1 image(s) could not be uploaded."}))
