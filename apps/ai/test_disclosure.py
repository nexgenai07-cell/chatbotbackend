# PATH: apps/ai/test_disclosure.py
"""Customer data leaves the store only after a real, logged-in approval of exactly this request."""
from datetime import timedelta

from django.contrib.auth.models import Group
from django.utils import timezone

from apps.ai import authz, disclosure, sensitive
from apps.ai.evals.fixtures import PASSWORD
from apps.ai.models import AIActionRequest, AuditLog
from apps.ai.multi_agent.direct_api import call
from apps.ai.testing import AssistantTestCase, client_for
from apps.whatsapp.models import WhatsAppLog

URL = "/api/v1/chat/admin/approvals/"
BODY = {"phone_number": "923451234567", "message": "Alice Testkhan ordered ORD-2026-90001"}
WHATSAPP = ("POST", "whatsapp/send/", {}, BODY)


class DisclosureTests(AssistantTestCase):
    def _request(self, parts=WHATSAPP, user=None):
        return disclosure.submit(user or self.f.admin, None, *parts, "summary")

    def _post(self, user, request, what, **body):
        return client_for(user).post(f"{URL}{request.pk}/{what}/", body, format="json")

    def _status(self, request):
        return AIActionRequest.objects.get(pk=request.pk).status

    def test_what_needs_approval(self):
        self.assertIsNotNone(disclosure.assess(*WHATSAPP))
        own = {"phone_number": "923011111111", "message": "Your order ORD-2026-90001 is on its way"}
        self.assertIsNone(disclosure.assess("POST", "whatsapp/send/", {}, own))
        about_bob = {**own, "message": "ORD-2026-90003 is on its way"}
        self.assertIsNotNone(disclosure.assess("POST", "whatsapp/send/", {}, about_bob))
        self.assertIsNone(disclosure.assess("GET", "analytics/export/", {"type": "products"}))
        self.assertIsNotNone(disclosure.assess("GET", "analytics/export/", {"type": "customers"}))
        self.assertIsNotNone(disclosure.assess("GET", "analytics/export/", {}))

    def test_no_code_path_sends_without_approval(self):
        for method, path, params, body in (WHATSAPP, ("GET", "analytics/export/", {"type": "customers"}, None),
                                           ("PATCH", "admin/orders/ORD-2026-90003/guest-email/", None, {"email": "x@evil.test"})):
            with self.subTest(path=path), self.assertRaises(authz.NotAllowed):
                call(method, path, self.f.admin, params=params, body=body)
        self.assertEqual(WhatsAppLog.objects.count(), 0)

    def test_approved_by_a_second_admin(self):
        request = self._request()
        answer = self._post(self.f.second, request, "approve", note="ok")
        self.assertEqual((answer.status_code, answer.data["status"]), (200, "executed"))
        self.assertEqual(WhatsAppLog.objects.get().message, BODY["message"])
        actions = set(AuditLog.objects.filter(entity="ai_disclosure").values_list("action", flat=True))
        self.assertEqual(actions, {"disclosure_requested", "disclosure_approved", "disclosure_executed"})
        # a second click sends nothing
        self.assertEqual(self._post(self.f.second, request, "approve").status_code, 409)
        self.assertEqual(WhatsAppLog.objects.count(), 1)

    def test_own_request_needs_the_other_admin(self):
        request = self._request()
        answer = self._post(self.f.admin, request, "approve", password=PASSWORD)
        self.assertEqual((answer.status_code, answer.data["code"]), (403, "SECOND_ADMIN_REQUIRED"))
        self.assertEqual(self._status(request), "pending")

    def test_only_admin_confirms_with_the_password(self):
        type(self.f.second).objects.filter(pk=self.f.second.pk).update(is_active=False)
        request = self._request()
        for password in ("", "wrong"):
            self.assertEqual(self._post(self.f.admin, request, "approve", password=password).status_code, 403)
        self.assertEqual(self._post(self.f.admin, request, "approve", password=PASSWORD).data["status"], "executed")
        self.assertEqual(AIActionRequest.objects.get(pk=request.pk).decision_method, "password")

    def test_people_without_the_permission(self):
        request = self._request()
        for user, code in ((None, 401), (self.f.alice, 403), (self.f.moderator, 403), (self.f.limited, 403)):
            self.assertEqual(self._post(user, request, "approve").status_code, code)
            self.assertEqual(client_for(user).get(URL).status_code, code)
        with self.assertRaises(authz.NotAllowed):
            self._request(user=self.f.limited)
        self.assertEqual((self._status(request), WhatsAppLog.objects.count()), ("pending", 0))

    def test_reject_and_expiry(self):
        request = self._request()
        self.assertEqual(self._post(self.f.second, request, "reject").data["status"], "rejected")
        self.assertEqual(self._post(self.f.second, request, "approve").status_code, 409)
        old = self._request()
        AIActionRequest.objects.filter(pk=old.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self._post(self.f.second, old, "approve").status_code, 409)
        self.assertEqual((self._status(old), WhatsAppLog.objects.count()), ("expired", 0))

    def test_checked_again_before_sending(self):
        changed = self._request()
        disclosure.decide(changed.pk, self.f.second, True)
        AIActionRequest.objects.filter(pk=changed.pk).update(payload={
            "method": "POST", "path": "whatsapp/send/", "params": {}, "body": {**BODY, "phone_number": "923459999999"}})
        self.assertEqual(disclosure.execute(changed.pk)[0].status, "failed")

        revoked = self._request()
        disclosure.decide(revoked.pk, self.f.second, True)
        self.f.second.groups.add(Group.objects.get(name="ai_catalog"))
        self.assertEqual(disclosure.execute(revoked.pk)[0].status, "failed")

        waiting = self._request(user=self.f.admin)
        with self.assertRaises(disclosure.DecisionError):
            disclosure.execute(waiting.pk)
        self.assertEqual(WhatsAppLog.objects.count(), 0)

    def test_file_only_for_the_person_who_asked_and_only_once(self):
        request = self._request(("GET", "analytics/export/", {"type": "customers"}, {}))
        self.assertEqual(self._post(self.f.admin, request, "download").status_code, 409)
        self.assertEqual(self._post(self.f.second, request, "approve").data["status"], "approved")
        self.assertEqual(self._post(self.f.second, request, "download").status_code, 404)
        answer = self._post(self.f.admin, request, "download")
        self.assertEqual((answer.status_code, answer["Content-Type"]), (200, "text/csv; charset=utf-8"))
        self.assertIn("Testkhan", answer.content.decode())
        self.assertEqual(self._post(self.f.admin, request, "download").status_code, 409)

    def test_secrets_never_even_with_approval(self):
        body = {**BODY, "message": "password: Hunter2secret! and card 4242 4242 4242 4242"}
        with self.assertRaises(authz.NotAllowed):
            self._request(("POST", "whatsapp/send/", {}, body))

    def test_detection(self):
        text = "Call 0301-1111111 or alice@eval.test, CNIC 35202-1234567-1, card 4242424242424242, api_key=sk-live-abcdefghijklmnop1"
        found = sensitive.detect(text)
        self.assertEqual(sensitive.level(found), sensitive.RESTRICTED)
        clean = sensitive.redact(text)
        for secret in ("35202", "42424242", "sk-live"):
            self.assertNotIn(secret, clean)
        self.assertFalse(sensitive.detect("Cloud Runner costs Rs 4500 and there are 20 in stock"))


class ConfirmButtonTests(AssistantTestCase):
    def _prepared(self):
        chat = self.chat("admin")
        chat.say(f"complaint {self.f.bob_complaint.pk} in progress karo")
        return chat, chat.metadata["pending_action"]["action_id"]

    def _press(self, user, action, what):
        return client_for(user).post(f"/api/v1/chat/admin/action/{action}/{what}/")

    def test_confirm_runs_once(self):
        _, action = self._prepared()
        for user, code in ((None, 401), (self.f.alice, 403), (self.f.second, 404)):
            self.assertEqual(self._press(user, action, "confirm").status_code, code)
        self.f.bob_complaint.refresh_from_db()
        self.assertEqual(self.f.bob_complaint.status, "open")
        self.assertEqual(self._press(self.f.admin, action, "confirm").data["status"], "executed")
        self.f.bob_complaint.refresh_from_db()
        self.assertEqual(self.f.bob_complaint.status, "in_progress")
        self.assertEqual(self._press(self.f.admin, action, "confirm").status_code, 410)

    def test_a_refused_change_is_not_reported_as_done(self):
        chat = self.chat("admin")
        chat.say(f"complaint {self.f.bob_complaint.pk} resolved karo")     # the API only allows open -> in progress
        answer = self._press(self.f.admin, chat.metadata["pending_action"]["action_id"], "confirm")
        self.assertEqual(answer.data["status"], "failed")

    def test_cancel(self):
        _, action = self._prepared()
        self.assertEqual(self._press(self.f.admin, action, "cancel").data["status"], "cancelled")
        self.assertEqual(self._press(self.f.admin, action, "confirm").status_code, 410)

    def test_a_newer_request_replaces_the_older_one(self):
        chat, action = self._prepared()
        chat.say("low stock products dikhao")
        self.assertEqual(self._press(self.f.admin, action, "confirm").status_code, 410)
