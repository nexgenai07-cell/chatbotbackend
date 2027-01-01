# PATH: apps/ai/test_router.py
import contextvars
import os
from unittest import mock

from apps.ai.models import AITrace
from apps.ai.multi_agent import ai_client, router
from apps.ai.testing import AssistantTestCase, client_for

KEYS = {"NEXGEN_MODEL": "claude-big", "NEXGEN_MODEL_SIMPLE": "small-paid", "NEXGEN_API_KEY": "k", "GEMINI_API_KEYS": "k",
        "GROQ_API_KEYS": "k"}


class RouterTests(AssistantTestCase):
    def _in_turn(self, user, text, work, channel="customer"):
        def run():
            with router.turn(user, text, channel, []):
                return work()
        return contextvars.copy_context().run(run)

    def test_private_messages_only_go_to_the_allowed_provider(self):
        with mock.patch.dict(os.environ, KEYS):
            public = self._in_turn(None, "show shoes", lambda: router.provider_allowed("gemini"))
            private = {p: self._in_turn(self.f.alice, "show my orders", lambda p=p: router.provider_allowed(p))
                       for p in ("nexgen", "gemini", "groq")}
            admin = self._in_turn(self.f.admin, "sales report", lambda: router.provider_allowed("groq"), "admin")
        self.assertTrue(public)
        self.assertEqual(private, {"nexgen": True, "gemini": False, "groq": False})
        self.assertFalse(admin)

    def test_the_call_itself_is_refused(self):
        with mock.patch.dict(os.environ, KEYS), self.assertRaises(router.ProviderNotAllowed):
            self._in_turn(self.f.alice, "show my orders", lambda: ai_client.client.chat.completions.create(
                model="gemini-3.5-flash", messages=[{"role": "user", "content": "x"}]))
        self.assertEqual(self.simulated.calls, [])

    def test_models_come_from_settings(self):
        with mock.patch.dict(os.environ, KEYS):
            simple, strong = self._in_turn(None, "x", lambda: (router.models("simple"), router.models("strong")))
        self.assertIn("small-paid", simple)
        self.assertEqual(strong[0], "claude-big")
        self.assertEqual(ai_client.provider_of("claude-x"), "nexgen")
        with mock.patch.dict(os.environ, {**KEYS, "AI_MODELS_STRONG": "one,two"}):
            self.assertEqual(self._in_turn(None, "x", lambda: router.models("strong")), ["one", "two"])

    def test_harder_questions_get_the_stronger_model(self):
        self.assertEqual(router.tier_for("show shoes"), "simple")
        self.assertEqual(router.tier_for("compare these two and explain why one is better"), "strong")

    def test_usage_is_recorded(self):
        chat = self.chat("alice")
        chat.say("show my orders")
        trace = AITrace.objects.get(session=chat.session)
        self.assertGreater(trace.tokens_in, 0)
        self.assertEqual((trace.model, trace.intent, trace.route), ("claude-simulated", "own_orders", "new_agent"))
        self.assertGreater(router.cost(next(iter(router._price_table())), 1000, 1000), 0)

    def test_monitoring(self):
        self.chat("alice").say("show my orders")
        url = "/api/v1/chat/admin/monitoring/"
        self.assertEqual(client_for(self.f.admin).get(url).data["totals"]["messages"], 1)
        for user, code in ((None, 401), (self.f.alice, 403), (self.f.limited, 403)):
            self.assertEqual(client_for(user).get(url).status_code, code)


class EveryModelDownTests(AssistantTestCase):
    model = "broken"

    def test_the_shop_still_answers(self):
        self.assertIn("2400", self.chat("guest").say("do you have Rose Mist"))
        self.assertIn("7 days", self.chat("guest").say("What is your return policy?"))
        self.assertNotIn("simulated outage", self.chat("alice").say("show my orders"))
