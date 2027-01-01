# PATH: apps/ai/test_permissions.py
"""Who may do what. The expected answers are written out here by hand on purpose, not computed from authz.TOOLS."""
import asyncio

from django.contrib.auth.models import AnonymousUser, Group

from apps.ai import authz
from apps.ai.multi_agent import extended, registry, tool_runner
from apps.ai.multi_agent.direct_api import call
from apps.ai.testing import AssistantTestCase, client_for

GUEST_TOOLS = set("""search_products get_product list_products suggest_products list_categories get_category
    list_product_reviews list_product_variants compare_products get_product_price check_product_availability
    get_related_products get_price_range list_active_sales recommend_products search_knowledge_base get_cart get_wishlist
    add_to_cart update_cart_item remove_cart_item clear_cart apply_coupon remove_coupon add_to_wishlist remove_from_wishlist
    bulk_remove_from_wishlist clear_wishlist""".split())
CUSTOMER_TOOLS = GUEST_TOOLS | set("""list_my_orders get_my_order track_my_order get_checkout_prefill get_my_order_stats
    get_my_profile cancel_my_order create_order_return create_complaint create_product_review update_product_review
    save_customer_address update_my_profile list_returns get_return_details list_complaints get_complaint_details
    list_complaint_messages post_complaint_message list_notifications get_notification mark_notification_read
    mark_all_notifications_read validate_discount delete_product_review""".split())
CATALOG_ONLY_MUST_NOT = set("""list_admin_orders get_admin_order_details admin_update_order_status list_admin_customers
    get_admin_customer_details send_notification get_profit_report get_revenue_report get_dashboard_summary
    admin_approve_qr_payment admin_reject_qr_payment list_pending_refunds mark_refund_sent list_payment_accounts
    search_audit_logs update_my_store generate_store_report bulk_update_order_status""".split())
NEVER = set("""login_user logout_user request_password_reset confirm_password_change delete_my_account enable_two_factor
    checkout_order create_payment_intent export_analytics_csv admin_reinstate_order revoke_all_sessions""".split())


class PermissionTests(AssistantTestCase):
    def _all(self):
        mcp, _ = tool_runner._load()
        return {t.name for t in asyncio.run(mcp.list_tools())}

    def test_every_mcp_tool_has_exactly_one_policy(self):
        tools = self._all()
        self.assertEqual(set(authz.TOOLS) & authz.BLOCKED, set())
        self.assertEqual(tools - set(authz.TOOLS) - authz.BLOCKED, set(), "tool without a policy")
        self.assertEqual((set(authz.TOOLS) | authz.BLOCKED) - tools, set(), "policy for a tool that does not exist")

    def test_matrix(self):
        """Every tool x every kind of person."""
        everyone = {"nobody": None, "anonymous": AnonymousUser(), "moderator": self.f.moderator, "alice": self.f.alice,
                    "admin": self.f.admin, "limited": self.f.limited}
        for tool in self._all():
            allowed = {name: authz.tool_decision(tool, user, {}).allowed for name, user in everyone.items()}
            with self.subTest(tool=tool):
                for name in ("nobody", "anonymous", "moderator"):
                    self.assertEqual(allowed[name], tool in GUEST_TOOLS)
                self.assertEqual(allowed["alice"], tool in CUSTOMER_TOOLS)
                if tool in NEVER:
                    self.assertFalse(any(allowed.values()))
                if tool in CATALOG_ONLY_MUST_NOT:
                    self.assertFalse(allowed["limited"])
                    self.assertTrue(allowed["admin"])

    def test_agents_are_only_offered_tools_their_role_may_use(self):
        for name in extended.CUSTOMER_READS + extended.CUSTOMER_WRITES:
            self.assertIn(name, CUSTOMER_TOOLS)
        for name in extended.ADMIN_READS + extended.ADMIN_WRITES:
            self.assertTrue(authz.tool_decision(name, self.f.admin).allowed, name)
        for agent in registry.AGENTS:
            self.assertFalse(set(registry.tool_names(agent)) & authz.BLOCKED, agent)

    def test_ownership_comes_from_the_database(self):
        alice = self.f.alice
        mine, other = self.f.alice_order.order_number, self.f.bob_order.order_number
        self.assertTrue(authz.tool_decision("get_my_order", alice, {"order_number": mine}).allowed)
        for tool, args in (("get_my_order", {"order_number": other}), ("cancel_my_order", {"order_number": other}),
                           ("create_order_return", {"order_number": other}), ("create_complaint", {"data": {"order": other}}),
                           ("get_return_details", {"return_id": self.f.bob_return.pk}),
                           ("get_complaint_details", {"complaint_id": self.f.bob_complaint.pk}),
                           ("post_complaint_message", {"complaint_id": str(self.f.bob_complaint.pk)}),
                           ("get_complaint_details", {"complaint_id": "1 OR 1=1"})):
            with self.subTest(tool=tool), self.assertRaises(tool_runner.ToolDenied):
                tool_runner.run_tool(tool, args, user=alice)

    def test_the_rest_api_refuses_too(self):
        """Second line of defence: the API itself, without authz."""
        client = client_for(self.f.alice)
        self.assertEqual(client.get(f"/api/v1/orders/{self.f.bob_order.order_number}/").status_code, 404)
        self.assertEqual(client.get("/api/v1/analytics/dashboard/").status_code, 403)
        self.assertEqual(client_for().get("/api/v1/orders/").status_code, 401)

    def test_admin_login_has_no_admin_power_in_the_shop_chat(self):
        token = authz.channel.set("customer")
        self.addCleanup(authz.channel.reset, token)
        self.assertEqual(authz.role_of(self.f.admin), authz.GUEST)
        self.assertFalse(authz.tool_decision("list_admin_orders", self.f.admin).allowed)

    def test_a_switched_off_account_is_a_guest(self):
        self.f.admin.is_active = False
        self.assertEqual(authz.role_of(self.f.admin), authz.GUEST)

    def test_one_group_limits_an_admin_to_that_scope(self):
        self.assertEqual(authz.scopes_of(self.f.admin), frozenset(authz.SCOPES))
        self.assertEqual(authz.scopes_of(self.f.limited), frozenset({"catalog"}))
        self.assertEqual(Group.objects.filter(name__startswith="ai_").count(), len(authz.SCOPES))

    def test_direct_api_is_closed_by_default(self):
        for method, path in (("GET", "users/"), ("DELETE", "products/1/"), ("GET", "products/../users/"), ("POST", "auth/login/"),
                             ("GET", "products/price-range/?x=1"), ("PATCH", "stores/me/")):
            with self.subTest(path=path), self.assertRaises(authz.NotAllowed):
                call(method, path, self.f.admin)
        with self.assertRaises(authz.NotAllowed):
            call("GET", "admin/audit-logs/", self.f.alice)
        with self.assertRaises(authz.NotAllowed):
            call("GET", "analytics/dashboard/", self.f.limited)

    def test_decisions_are_recorded(self):
        chat = self.chat("alice")
        chat.say("show my order ORD-2026-90003")
        from apps.ai.models import AITrace
        trace = AITrace.objects.get(session=chat.session)
        self.assertEqual((trace.role, trace.user_id), ("customer", self.f.alice.pk))
        self.assertTrue(any(not d["allowed"] and d["reason"] == "not_owner" for d in trace.decisions))


class ChatSessionTests(AssistantTestCase):
    """Knowing a session key is not a login."""

    def test_history(self):
        chat = self.chat("alice")
        chat.say("show my orders")
        url = f"/api/v1/chat/session/{chat.session.session_key}/history/"
        self.assertEqual(client_for(self.f.alice).get(url).status_code, 200)
        self.assertEqual(client_for().get(url).status_code, 401)
        for other in (self.f.bob, self.f.admin):
            self.assertIn(client_for(other).get(url).status_code, (403, 404))

    def test_admin_history(self):
        url = f"/api/v1/chat/session/{self.chat('admin').session.session_key}/history/"
        self.assertEqual(client_for(self.f.admin).get(url).status_code, 200)
        for other in (None, self.f.alice, self.f.second):
            self.assertIn(client_for(other).get(url).status_code, (401, 403, 404))

    def test_admin_session_needs_an_admin(self):
        url = "/api/v1/chat/admin/session/start/"
        self.assertEqual(client_for().post(url).status_code, 401)
        self.assertEqual(client_for(self.f.alice).post(url).status_code, 403)
