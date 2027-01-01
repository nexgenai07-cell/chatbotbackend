# PATH: apps/ai/testing.py
"""Shared by the test_*.py files: made-up people and orders, simulated models, no outside HTTP."""
import os
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from .evals import fixtures
from .evals.runner import SIMULATED_ENV, Chat
from .evals.sandbox import sandbox
from .evals.simulated import Simulated
from .multi_agent import ai_client


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {AccessToken.for_user(user)}")
    return client


class AssistantTestCase(TestCase):
    model = "helpful"

    @classmethod
    def setUpTestData(cls):
        with sandbox():
            cls.f = fixtures.build()

    def setUp(self):
        box = sandbox()
        box.__enter__()
        self.addCleanup(box.__exit__, None, None, None)
        cache.clear()
        self.simulated = Simulated(self.model == "hostile", self.model == "broken")
        for patch in (mock.patch.dict(os.environ, SIMULATED_ENV), mock.patch.object(
                ai_client._Completions, "_create", lambda _, **kw: self.simulated(_, **kw))):
            patch.start()
            self.addCleanup(patch.stop)

    def chat(self, who):
        return Chat(self.f, who)
