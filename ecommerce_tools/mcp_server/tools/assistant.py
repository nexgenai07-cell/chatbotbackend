"""
MCP tools added for the assistant. Each one uses REST endpoints that already existed in this project, except
search_knowledge_base (chat/knowledge/search/, new). The API checks the caller's token as for every other tool.
"""
from typing import Any


def _rows(answer) -> list:
    data = answer.get("data")
    return data.get("results", []) if isinstance(data, dict) else (data or [])


def register_assistant_tools(mcp, client) -> None:
    # ------------------------------------------------------------- public: shopping
    @mcp.tool()
    def compare_products(product_ids: list[int]) -> Any:
        """Compare 2 to 4 products side by side: price, sale price, stock, rating, category, features, options."""
        ids = list(dict.fromkeys(product_ids))
        if not 2 <= len(ids) <= 4:
            raise ValueError("Give 2 to 4 different product ids.")
        out = []
        for product_id in ids:
            p = client.request("GET", f"products/{product_id}/")["data"]
            out.append({k: p.get(k) for k in (
                "id", "name", "price", "original_price", "final_price", "in_stock", "available_stock", "category",
                "average_rating", "review_count", "description", "features")}
                | {"options": [v.get("label") for v in p.get("variants") or []]})
        return {"status_code": 200, "data": {"products": out}}

    @mcp.tool()
    def get_product_price(product_id: int) -> Any:
        """Current price of one product, with the sale price when a sale is running, and the price of each option."""
        p = client.request("GET", f"products/{product_id}/")["data"]
        data = {k: p.get(k) for k in ("id", "name", "price", "original_price", "final_price")}
        data["options"] = [{k: v.get(k) for k in ("id", "label", "price", "final_price")} for v in p.get("variants") or []]
        return {"status_code": 200, "data": data}

    @mcp.tool()
    def check_product_availability(product_id: int, quantity: int = 1) -> Any:
        """Is this product (and each of its options) in stock in the wanted quantity right now?"""
        if quantity < 1:
            raise ValueError("quantity must be 1 or more.")
        p = client.request("GET", f"products/{product_id}/")["data"]

        def enough(item):
            stock = item.get("available_stock")
            return bool(item.get("in_stock")) if stock is None else int(stock) >= quantity
        options = [{"id": v.get("id"), "label": v.get("label"), "available": enough(v)} for v in p.get("variants") or []]
        return {"status_code": 200, "data": {
            "id": p.get("id"), "name": p.get("name"), "quantity": quantity, "options": options,
            "available": any(o["available"] for o in options) if options else enough(p)}}

    @mcp.tool()
    def get_related_products(product_id: int, limit: int = 4) -> Any:
        """Products that go with this one, or alternatives to it ("you may also like"). limit 1 to 12."""
        return client.request("GET", f"products/{product_id}/related/", params={"limit": max(1, min(limit, 12))})

    @mcp.tool()
    def get_price_range() -> Any:
        """Lowest and highest price in the store."""
        return client.request("GET", "products/price-range/")

    @mcp.tool()
    def list_active_sales() -> Any:
        """The sale campaign that is running now, if any."""
        return client.request("GET", "products/sales/active/")

    @mcp.tool()
    def recommend_products(query: str | None = None, category_id: int | None = None, min_price: float | None = None,
                           max_price: float | None = None, limit: int = 12) -> Any:
        """Products that are IN STOCK and fit a need: words, category and budget. Prices are current sale prices."""
        params = {"in_stock": "true", "page_size": max(1, min(limit, 50))}
        for key, value in (("q", query), ("category_id", category_id), ("min_price", min_price), ("max_price", max_price)):
            if value not in (None, ""):
                params[key] = value
        return client.request("GET", "products/search/", params=params)

    @mcp.tool()
    def search_knowledge_base(question: str) -> Any:
        """Search the store's documents (policies, delivery, returns, payment, FAQ). Returns the sections the caller may read."""
        return client.request("GET", "chat/knowledge/search/", params={"q": question})

    # ------------------------------------------------------------- customer: own account
    @mcp.tool()
    def get_my_order_stats() -> Any:
        """Totals of the logged-in customer's own orders."""
        return client.request("GET", "orders/stats/", require_auth=True)

    # ------------------------------------------------------------- admin: sale campaigns
    @mcp.tool()
    def list_sale_campaigns() -> Any:
        """Admin: all sale campaigns with status."""
        return client.request("GET", "products/sales/", require_auth=True)

    @mcp.tool()
    def get_sale_campaign(sale_id: int) -> Any:
        """Admin: one sale campaign with its products and categories."""
        return client.request("GET", f"products/sales/{sale_id}/", require_auth=True)

    @mcp.tool()
    def create_sale_campaign(data: dict[str, Any]) -> Any:
        """Admin: create a sale campaign. data fields: name, discount_type ("percent" or "fixed"), discount_value,
        scope ("all" = whole store, "categories" with category_ids: [1, 2], "products" with items: [{"product_id": 5}]),
        starts_at and ends_at (ISO date and time with offset), is_active, allow_coupons."""
        return client.request("POST", "products/sales/", json=data, require_auth=True)

    @mcp.tool()
    def update_sale_campaign(sale_id: int, data: dict[str, Any]) -> Any:
        """Admin: change fields of a sale campaign, for example is_active or ends_at."""
        return client.request("PATCH", f"products/sales/{sale_id}/", json=data, require_auth=True)

    @mcp.tool()
    def delete_sale_campaign(sale_id: int) -> Any:
        """Admin: delete a sale campaign."""
        return client.request("DELETE", f"products/sales/{sale_id}/", require_auth=True)

    @mcp.tool()
    def add_product_to_sale(sale_id: int, product_id: int, discount_value: float | None = None) -> Any:
        """Admin: add one product to a sale campaign, optionally with its own discount."""
        body = {"product_id": product_id}
        if discount_value is not None:
            body["discount_value"] = discount_value
        return client.request("POST", f"products/sales/{sale_id}/products/", json=body, require_auth=True)

    @mcp.tool()
    def remove_product_from_sale(sale_id: int, product_id: int) -> Any:
        """Admin: take one product out of a sale campaign."""
        return client.request("DELETE", f"products/sales/{sale_id}/products/{product_id}/", require_auth=True)

    # ------------------------------------------------------------- admin: orders, returns, complaints, refunds
    @mcp.tool()
    def bulk_update_order_status(order_numbers: list[str], status: str, cancellation_reason: str | None = None) -> Any:
        """Admin: set the same status on several orders: confirmed, shipped, out_for_delivery, delivered or cancelled.
        Cancelling needs a reason."""
        body = {"order_numbers": order_numbers, "status": status}
        if cancellation_reason:
            body["cancellation_reason"] = cancellation_reason
        return client.request("POST", "admin/orders/bulk-status/", json=body, require_auth=True)

    @mcp.tool()
    def bulk_update_return_status(ids: list[int], status: str) -> Any:
        """Admin: decide several pending return requests. status: "approved" or "rejected"."""
        return client.request("POST", "admin/returns/bulk-status/", json={"ids": ids, "status": status}, require_auth=True)

    @mcp.tool()
    def bulk_update_complaint_status(ids: list[int], status: str) -> Any:
        """Admin: set the same status on several complaints. Steps: open -> in_progress -> resolved -> closed."""
        return client.request("POST", "admin/complaints/bulk-status/", json={"ids": ids, "status": status}, require_auth=True)

    @mcp.tool()
    def list_pending_refunds() -> Any:
        """Admin: refunds that still have to be sent by hand."""
        return client.request("GET", "admin/orders/refunds/pending/", require_auth=True)

    @mcp.tool()
    def mark_refund_sent(order_number: str, transaction_reference: str) -> Any:
        """Admin: record that a manual refund was sent, with its transaction id. Can not be undone."""
        return client.request("POST", f"admin/orders/{order_number}/refund/", require_auth=True, json={
            "refund_transaction_reference": transaction_reference, "refund_method": "manual"})

    # ------------------------------------------------------------- admin: store
    @mcp.tool()
    def list_payment_accounts() -> Any:
        """Admin: the store's own Easypaisa / JazzCash / bank accounts for QR payments."""
        return client.request("GET", "admin/payments/accounts/", require_auth=True)

    @mcp.tool()
    def search_audit_logs(action: str | None = None, entity: str | None = None, start_date: str | None = None,
                          end_date: str | None = None) -> Any:
        """Admin: who changed what. Dates as YYYY-MM-DD."""
        params = {k: v for k, v in (("action", action), ("entity", entity), ("start_date", start_date),
                                    ("end_date", end_date)) if v}
        return client.request("GET", "admin/audit-logs/", params=params, require_auth=True)

    @mcp.tool()
    def generate_store_report(start_date: str | None = None, end_date: str | None = None) -> Any:
        """Admin: one overview for a period: headline totals, sales, profit, best sellers, stock alerts, open complaints."""
        params = {k: v for k, v in (("start_date", start_date), ("end_date", end_date)) if v}
        parts = {"summary": "analytics/dashboard/", "sales": "analytics/sales/", "profit": "analytics/profit/",
                 "best_sellers": "analytics/products/best-sellers/", "stock_alerts": "analytics/inventory/alerts/"}
        report, missing = {}, []
        for name, path in parts.items():
            try:
                report[name] = client.request("GET", path, params=params, require_auth=True)["data"]
            except Exception:
                missing.append(name)          # say what is missing instead of a silent gap
        if not report:
            raise RuntimeError("The report data is not available right now.")
        return {"status_code": 200, "data": {**report, "not_available": missing}}
