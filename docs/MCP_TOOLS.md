# MCP tools

173 tools are registered in `ecommerce_tools/mcp_server/server.py`; 24 of them are new (`tools/assistant.py`). This list is taken from the running code: names, arguments and rules are the real ones.

How a call runs: the model asks for a tool → `apps/ai/authz.py` checks the role from the server's user record and the ownership of the record → write tools wait for a confirmation (and an admin approval when data leaves the store) → the tool calls the store's REST API with that user's own token, so the API checks permissions again. A tool without a rule is refused. `?` marks an optional argument.

Errors: a tool raises with the API's status and message; the assistant then says that the action did not happen. Timeout: `ECOMMERCE_API_TIMEOUT` (15 s). A failed call is not repeated automatically, so a change can not run twice.

## Read tools: 67

| Tool | Arguments | Who | What it does |
|---|---|---|---|
| `admin_get_payment_qr_image` | - | admin with `payments` | Admin only: get the store's current payment QR image: {store_id, qr_image_url, is_default, updated_at}. is_default=true means no custom QR has been uploaded and a placeholder is in use. |
| `admin_get_qr_payment_stats` | start_date?, end_date? | admin with `payments` | Admin only: numbers for the QR Payments stat cards: total, pending_review, approved, rejected, refunded, duplicate_warnings, submitted_today, awaiting_proof, approved_amount, pending_amount. Optional start_date/end_date (YYYY-MM-D |
| `admin_list_pending_qr_payments` | page?, page_size? | admin with `payments` | Admin only: the review queue, i.e. QR payments with status under_review, oldest submission first. Paginated {count, next, previous, results}; each result has order_number, customer, amount, screenshot_url, transaction_id, submitte |
| `admin_list_qr_payments` | status?, search?, start_date?, end_date?, min_amount?, max_amount?, duplicate?, ordering?, page?, page_size? | admin with `payments` | Admin only: the QR Payments page list. Every QR payment that has a submitted proof, in ANY status, filtered server-side. Paginated {count, next, previous, results}. status: under_review (aliases pending, pending_review), paid (ali |
| `check_category_name` | name, exclude_id? | admin with `catalog` | Check category-name availability; admin JWT required. |
| `check_discount_code` | code, exclude_id? | admin with `catalog` | Check whether a discount code already exists. Optional exclude_id is useful while editing a discount. Admin authentication required. |
| `check_product_availability` **new** | product_id, quantity? | guest, customer (own data), admin | Is this product (and each of its options) in stock in the wanted quantity right now? |
| `check_product_name` | name, exclude_id? | admin with `catalog` | Check product-name availability; admin JWT required. |
| `check_product_sku` | sku, exclude_id? | admin with `catalog` | Check product-SKU availability; admin JWT required. |
| `compare_products` **new** | product_ids | guest, customer (own data), admin | Compare 2 to 4 products side by side: price, sale price, stock, rating, category, features, options. |
| `filter_admin_orders` | params? | admin with `orders` | Admin-only: filter orders using supported query params such as status, start_date, end_date, search, customer_id, and page. |
| `generate_store_report` **new** | start_date?, end_date? | admin with `reports` | Admin: one overview for a period: headline totals, sales, profit, best sellers, stock alerts, open complaints. |
| `get_admin_customer_details` | customer_id | admin with `customers` | Admin-only: retrieve customer details, including order count and total spent. |
| `get_admin_order_details` | order_number | admin with `orders` | Admin-only: retrieve full order details by order number. |
| `get_best_selling_products` | start_date?, end_date?, limit?, category_id?, ordering?, page?, page_size? | admin with `reports` | Admin only: top products by sales. ordering: -total_sold (default), total_sold, -total_revenue or total_revenue (anything else returns 400). category_id accepts one id or comma-separated ids, e.g. "3" or "3,5". Without `page` the  |
| `get_cart` | session_key? | guest, customer (own data) | Get the current cart (items, subtotal, discount_amount, total, coupon). Public endpoint. Guests: pass session_key (from an earlier response) to reuse their cart; omit it to start a new guest cart. The API auto-removes a coupon tha |
| `get_category` | category_id | guest, customer (own data), admin | Get public category details by ID. |
| `checkout_order` | data | customer (own cart), only after the customer's own "confirm" | Place an order from the cart. The model can not call it. |
| `guest_checkout_order` | data, session_key | guest (own cart), only after the guest's own "confirm" | Place an order from the guest cart. The model can not call it. |
| `get_checkout_prefill` | - | customer (own data) | Get the authenticated customer's saved address and phone for checkout. |
| `get_complaint_details` | complaint_id | customer (own data), admin with `customers` | Get complaint details by ID, subject to API ownership permissions. |
| `get_customer_growth` | start_date?, end_date?, period? | admin with `reports` | Admin only: new customer signups grouped by period. period: daily (default), weekly, monthly, quarter or year (note: quarter/year, not quarterly/yearly; an invalid value falls back to daily). Dates are YYYY-MM-DD. |
| `get_dashboard_summary` | - | admin with `reports` | Admin only: headline numbers for the dashboard home page: total_revenue, total_orders, total_customers, total_products, revenue_growth, orders_growth, pending_orders, low_stock_products, today_revenue, today_orders, pending_review |
| `get_discount` | discount_id | admin with `catalog` | Get one discount by ID. Admin authentication required. |
| `get_inventory_alerts` | - | admin with `catalog` | Admin only: active, non-deleted products whose available stock (total_stock - reserved_stock) is at or below their low_stock_threshold. Each row has product_id, name, total_stock, reserved_stock, available_stock, low_stock_thresho |
| `get_low_performing_products` | limit?, category_id?, page?, page_size? | admin with `reports` | Admin only: least-sold active products. category_id accepts one id or comma-separated ids. Without `page` the result is a plain list capped at `limit`; with `page` (and optional page_size) it returns {count, next, previous, result |
| `get_low_stock_products` | filters? | admin with `catalog` | Get low-stock products; admin JWT required. |
| `get_my_order` | order_number | customer (own data) | Get details for an order belonging to the authenticated customer. |
| `get_my_order_stats` **new** | - | customer (own data) | Totals of the logged-in customer's own orders. |
| `get_my_profile` | - | customer (own data), admin | Get the logged-in user's profile (admin or customer): id, name, email, phone, profile_picture, role, email_verified, phone_verified, has_password (false = Google account with no password yet), two_factor_enabled, saved addresses,  |
| `get_my_store` | - | admin with `store` | Get the current store's details: id, name, logo, subdomain, phone, address, plan, is_active, created_at, updated_at. Single-store setup, so this always returns the one store. Authentication required (any logged-in user). |
| `get_notification` | notification_id | customer (own data), admin | Get one notification by id (from list_notifications). Returns 404 if it does not exist or is not visible to the current user. |
| `get_open_complaints_count` | - | admin with `customers` | Count of not-yet-resolved complaints (status open or in_progress). A customer token returns only that customer's own count; an admin token returns the count across all customers. Authentication required. Response: {"open_count": < |
| `get_orders_analytics` | start_date?, end_date? | admin with `reports` | Admin only: order counts broken down by status ({total, by_status:[{status, count}]}), for status pie/bar charts. Counts ALL orders in the date range, whatever their status. Dates are YYYY-MM-DD. |
| `get_price_range` **new** | - | guest, customer (own data), admin | Lowest and highest price in the store. |
| `get_product` | product_id | guest, customer (own data), admin | Get public product details by ID. |
| `get_product_price` **new** | product_id | guest, customer (own data), admin | Current price of one product, with the sale price when a sale is running, and the price of each option. |
| `get_profit_report` | start_date?, end_date?, period?, status? | admin with `reports` | Admin only: full profit report with a whole-range `summary` and per-period `data`. Includes units_sold, avg selling price and cost per unit, total_revenue, total_cost (COGS), total_markup, gross_profit, markup_percent, profit_perc |
| `get_related_products` **new** | product_id, limit? | guest, customer (own data), admin | Products that go with this one, or alternatives to it ("you may also like"). limit 1 to 12. |
| `get_return_details` | return_id | customer (own data), admin with `orders` | Get one return request by its numeric ID, subject to API ownership permissions. |
| `get_revenue_report` | start_date?, end_date?, period?, status? | admin with `reports` | Admin only: revenue per period (period, revenue) plus total_cost, gross_profit, markup and margin percentages. Dates are YYYY-MM-DD. period: daily, weekly, monthly or yearly. status: sold (default), cancelled, refunded, all, or an |
| `get_sale_campaign` **new** | sale_id | admin with `catalog` | Admin: one sale campaign with its products and categories. |
| `get_sales_report` | start_date?, end_date?, period?, status? | admin with `reports` | Admin only: sales per period (date, total_orders, total_revenue, total_units) plus cost/profit/markup metrics for each period and a summary. Revenue is product sales only (excludes shipping, before coupon discount). Dates are YYYY |
| `get_wishlist` | session_key? | guest, customer (own data) | Get the current wishlist with product cards (price, stock, rating, category). Public endpoint. Guests: pass session_key (from an earlier response) to reuse their wishlist; omit it to start a new one. |
| `list_active_sales` **new** | - | guest, customer (own data), admin | The sale campaign that is running now, if any. |
| `list_admin_customers` | search? | admin with `customers` | Admin-only: list customers; optional search matches name, phone, or email. |
| `list_admin_orders` | params? | admin with `orders` | Admin-only: list orders. Optional params are passed through to the existing API. |
| `list_admin_product_reviews` | status?, product_id?, page?, page_size? | admin with `catalog` | List reviews in the admin moderation queue. status can be pending, approved, rejected, or all. Admin authentication required. |
| `list_categories` | search?, start_date?, end_date?, ordering?, page?, page_size? | guest, customer (own data), admin | List public categories with optional search, date filters, ordering and pagination. |
| `list_complaint_messages` | complaint_id | customer (own data), admin with `customers` | Get the full message thread of a complaint in chronological order (both customer and admin messages). complaint_id is the numeric complaint ID. Authentication required; a customer can only read their own complaints, an admin can r |
| `list_complaints` | params? | customer (own data), admin with `customers` | List complaints visible to the authenticated user; admin/customer visibility is enforced by DRF. |
| `list_customer_behavior` | action?, entity_type? | admin with `customers` | Admin only: list raw customer behavior records (newest first). Optional filters: action (view, search, cart_add, wishlist, purchase) and entity_type (e.g. product, category, search_query). Useful for debugging tracking and the rec |
| `list_discounts` | search?, discount_type?, status?, ordering?, page?, page_size? | admin with `catalog` | List admin discounts. Optional filters: search, discount_type (percent/fixed), status (active/inactive/expired), ordering, page, page_size. Admin authentication required. |
| `list_my_orders` | params? | customer (own data) | List the authenticated customer's orders. Optional params include page, start_date, and end_date. |
| `list_notifications` | type?, is_read?, page?, page_size? | customer (own data), admin | List the current user's notifications, newest first. Optional filters: type (order, promotion or system; any other value is ignored) and is_read (true = read only, false = unread only). Paginated: returns {count, next, previous, r |
| `list_payment_accounts` **new** | - | admin with `payments` | Admin: the store's own Easypaisa / JazzCash / bank accounts for QR payments. |
| `list_pending_refunds` **new** | - | admin with `payments` | Admin: refunds that still have to be sent by hand. |
| `list_product_reviews` | product_id, page?, page_size? | guest, customer (own data), admin | List approved public reviews for a product, including rating summary and can_review. Public endpoint; authentication may personalize can_review. |
| `list_product_variants` | product_id | guest, customer (own data), admin | List product variants; admin JWT required. |
| `list_products` | search?, page?, page_size?, ordering?, filters? | guest, customer (own data), admin | List products with optional search, pagination, ordering and query filters. |
| `list_returns` | params? | customer (own data), admin with `orders` | List return requests visible to the authenticated user; admins may see all according to DRF permissions. |
| `list_sale_campaigns` **new** | - | admin with `catalog` | Admin: all sale campaigns with status. |
| `recommend_products` **new** | query?, category_id?, min_price?, max_price?, limit? | guest, customer (own data), admin | Products that are IN STOCK and fit a need: words, category and budget. Prices are current sale prices. |
| `search_audit_logs` **new** | action?, entity?, start_date?, end_date? | admin with `store` | Admin: who changed what. Dates as YYYY-MM-DD. |
| `search_knowledge_base` **new** | question | guest, customer (own data), admin | Search the store's documents (policies, delivery, returns, payment, FAQ). Returns the sections the caller may read. |
| `search_products` | query?, filters? | guest, customer (own data), admin | Search products through the existing public search endpoint. |
| `suggest_products` | query | guest, customer (own data), admin | Get public product autocomplete suggestions. |
| `track_my_order` | order_number | customer (own data) | Get tracking/status information for the authenticated customer's order. |
| `validate_discount` | code, order_amount | customer (own data), admin with `catalog` | Validate a discount code for a checkout order amount and return discount_amount/final_amount. Authenticated user required; this does not create an order or redeem the coupon. |

## Write tools (preview, then a confirmation, before anything runs): 64

| Tool | Arguments | Who | What it does |
|---|---|---|---|
| `add_product_to_sale` **new** | sale_id, product_id, discount_value? | admin with `catalog` | Admin: add one product to a sale campaign, optionally with its own discount. |
| `add_to_cart` | product_id, quantity?, variant_id?, session_key? | guest, customer (own data) | Add a product to the cart (quantity >= 1). variant_id is REQUIRED when the product has variants (color/size) and must be omitted when it has none. Quantity is validated against available stock. Adding an existing line increases it |
| `add_to_wishlist` | product_id, session_key? | guest, customer (own data) | Add a product to the wishlist. Safe to repeat: an existing product is not duplicated and the message says so. Fails if the product is inactive/deleted. Guests: pass session_key. |
| `adjust_product_stock` | product_id, delta, reason, note? | admin with `catalog` | Adjust product stock atomically through the API; admin JWT required. |
| `adjust_variant_stock` | product_id, variant_id, delta, reason, note? | admin with `catalog` | Adjust variant stock atomically; admin JWT required. |
| `admin_approve_qr_payment` | order_number | admin with `payments` | Admin only: approve ONE QR payment (PUT, no body). Effect: payment -> paid, order -> confirmed, stock is confirmed (total and reserved stock reduced), customer is notified. Works on a first review or a re-review after an earlier r |
| `admin_bulk_approve_qr_payments` | order_numbers | admin with `payments` | Admin only: approve MANY QR payments in one request. order_numbers is a non-empty list such as ["ORD-2026-00001", "ORD-2026-00002"]. Each order runs through the same rules as admin_approve_qr_payment. Always 200 with {approved_ids |
| `admin_bulk_reject_qr_payments` | order_numbers, reason | admin with `payments` | Admin only: reject MANY QR payments in one request. order_numbers is a non-empty list; reason is MANDATORY and the same reason is applied and shown to every customer. Each order follows the 3-strike rule of admin_reject_qr_payment |
| `admin_reject_qr_payment` | order_number, reason | admin with `payments` | Admin only: reject ONE QR payment. reason is MANDATORY (shown to the customer). Rejections 1 and 2: payment -> rejected, order stays pending_payment, stock stays reserved, customer must re-upload proof. 3rd rejection: the order is |
| `admin_respond_to_complaint` | complaint_id, response | admin with `customers` | Admin-only: send a response to a complaint; the API marks it resolved. |
| `admin_update_complaint_status` | complaint_id, status | admin with `customers` | Admin-only: update complaint status using a status accepted by the existing API serializer. |
| `admin_update_order_status` | order_number, data | admin with `orders` | Admin-only: update order status. data may contain status, tracking_number, and cancellation_reason; DRF enforces business rules. |
| `admin_update_return_status` | return_id, status | admin with `orders` | Admin-only: update a return status. Use only a status accepted by the existing API serializer. |
| `apply_coupon` | code, session_key? | guest, customer (own data) | Apply a discount coupon code to the cart. Fails if the code is invalid/inactive, expired, or the cart subtotal is below the coupon's minimum order amount. Returns discount_amount and the new total. Guests: pass session_key. |
| `bulk_delete_categories` | ids | admin with `catalog` | Soft-delete multiple categories; admin JWT required. |
| `bulk_delete_discounts` | ids | admin with `catalog` | Soft-delete multiple discounts by their integer IDs. Admin authentication required. |
| `bulk_delete_products` | ids | admin with `catalog` | Soft-delete multiple products by ID; admin JWT required. |
| `bulk_remove_from_wishlist` | item_ids, session_key? | guest, customer (own data) | Remove several wishlist entries in one request. item_ids are WISHLIST ITEM ids from get_wishlist (non-empty list). Unknown ids are ignored; removed_count in the response shows how many were deleted. Guests: pass session_key. |
| `bulk_update_complaint_status` **new** | ids, status | admin with `customers` | Admin: set the same status on several complaints. Steps: open -> in_progress -> resolved -> closed. |
| `bulk_update_order_status` **new** | order_numbers, status, cancellation_reason? | admin with `orders` | Admin: set the same status on several orders: confirmed, shipped, out_for_delivery, delivered or cancelled. Cancelling needs a reason. |
| `bulk_update_return_status` **new** | ids, status | admin with `orders` | Admin: decide several pending return requests. status: "approved" or "rejected". |
| `cancel_my_order` | order_number, data? | customer (own data) | Request cancellation of the authenticated customer's order; API rules determine eligibility. |
| `clear_cart` | session_key? | guest, customer (own data) | Remove ALL items from the cart and detach any applied coupon. Guests: pass session_key. |
| `clear_wishlist` | session_key? | guest, customer (own data) | Remove ALL items from the wishlist. Guests: pass session_key. |
| `create_category` | data, image_path? | admin with `catalog` | Create a category; admin JWT required. Optional image_path uploads an image. |
| `create_complaint` | data | customer (own data) | Create a complaint using JSON. Supply fields accepted by the existing CreateComplaintSerializer; DRF validates order ownership. |
| `create_discount` | data | admin with `catalog` | Create a discount coupon. Expected fields include code, type (percent/fixed), value, min_order_amount, start_date, end_date, and optional is_active. Admin authentication required. |
| `create_order_return` | order_number, reason | customer (own data) | Create a return request for an eligible delivered order. The API validates eligibility and duplicate requests. |
| `create_product` | data, image_path? | admin with `catalog` | Create a product; admin JWT required. Include all serializer-required fields such as purchase_price when required by the API. |
| `create_product_review` | product_id, rating, comment? | customer (own data) | Submit a review for a product (rating 1-5, optional comment). Requires authentication and API purchase-eligibility checks; regular customer reviews may be pending admin approval. |
| `create_product_variant` | product_id, data | admin with `catalog` | Create a product variant; admin JWT required. |
| `create_sale_campaign` **new** | data | admin with `catalog` | Admin: create a sale campaign. data fields: name, discount_type ("percent" or "fixed"), discount_value, scope ("all" = whole store, "categories" with category_ids: [1, 2], "products" with items: [{"product_id": 5}]), starts_at and |
| `delete_category` | category_id | admin with `catalog` | Soft-delete a category; admin JWT required. |
| `delete_discount` | discount_id | admin with `catalog` | Soft-delete a discount by ID (the API marks it deleted/inactive). Admin authentication required. |
| `delete_product` | product_id | admin with `catalog` | Soft-delete a product through the existing API; admin JWT required. |
| `delete_product_image` | product_id, image_id | admin with `catalog` | Delete a product image; admin JWT required. |
| `delete_product_review` | review_id | customer (own data), admin with `catalog` | Soft-delete the authenticated user's own review. Requires authentication and review ownership. |
| `delete_product_variant` | product_id, variant_id | admin with `catalog` | Soft-delete a product variant; admin JWT required. |
| `delete_sale_campaign` **new** | sale_id | admin with `catalog` | Admin: delete a sale campaign. |
| `mark_all_notifications_read` | - | customer (own data), admin | Mark ALL of the current user's unread notifications as read. Returns {message, updated_count}. |
| `mark_notification_read` | notification_id | customer (own data), admin | Mark one notification as read (PUT). Returns the updated notification. 404 if it does not exist or is not visible to the current user. Note: a broadcast is one shared row, so reading it marks it read for every customer. |
| `mark_refund_sent` **new** | order_number, transaction_reference | admin with `payments` | Admin: record that a manual refund was sent, with its transaction id. Can not be undone. |
| `moderate_product_review` | review_id, action | admin with `catalog` | Approve or reject a review in the admin moderation queue. action must be approve or reject. Admin authentication required. |
| `partial_update_category` | category_id, data, image_path? | admin with `catalog` | Partially update a category; admin JWT required. |
| `partial_update_my_store` | data, logo_path? | admin with `store` | Partially update the store (PATCH); admin JWT required. Send only the fields to change: name, phone, address, is_active. id, subdomain, plan, created_at and updated_at are read-only and ignored. Optional logo_path uploads a new lo |
| `partial_update_product` | product_id, data | admin with `catalog` | Partially update a product; admin JWT required. |
| `post_complaint_message` | complaint_id, message | customer (own data), admin with `customers` | Add a message to a complaint thread. Allowed for the complaint's owning customer or any admin; the other party is notified. Posting a message NEVER changes the complaint status (use admin_update_complaint_status for that). message |
| `remove_cart_item` | item_id, session_key? | guest, customer (own data) | Remove one line from the cart. item_id is the CART ITEM id from get_cart (not the product id). Guests: pass session_key. |
| `remove_coupon` | session_key? | guest, customer (own data) | Remove the coupon currently applied to the cart. Guests: pass session_key. |
| `remove_from_wishlist` | item_id, session_key? | guest, customer (own data) | Remove one wishlist entry. item_id is the WISHLIST ITEM id from get_wishlist (not the product id). Guests: pass session_key. |
| `remove_product_from_sale` **new** | sale_id, product_id | admin with `catalog` | Admin: take one product out of a sale campaign. |
| `save_customer_address` | data | customer (own data) | Save the authenticated customer's shipping address. data uses shipping_address, city, and optional postal_code/phone. |
| `send_notification` | title, message, user_id?, type?, sent_via?, reference_type?, reference_id? | admin with `customers` | Admin only: create and send a notification. title and message are required. user_id = one specific user; omit it for a BROADCAST to all customers. type: system (default), order or promotion. sent_via (channel): web (default), in_a |
| `set_primary_product_image` | product_id, image_id | admin with `catalog` | Set a product image as primary; admin JWT required. |
| `update_cart_item` | item_id, quantity, session_key? | guest, customer (own data) | Set the quantity of a cart line. item_id is the CART ITEM id from get_cart (not the product id). quantity=0 removes the line. Must not exceed available stock. Guests: pass session_key. |
| `update_category` | category_id, data, image_path? | admin with `catalog` | Fully update a category; admin JWT required. |
| `update_discount` | discount_id, data, partial? | admin with `catalog` | Update a discount by ID. PATCH is used by default; set partial=false to use PUT. Admin authentication required. Send is_active=true to restore a soft-deleted discount if allowed by the API. |
| `update_my_profile` | name | customer (own data) | Update the logged-in user's NAME (PATCH). Email and phone are read-only here: use request_email_change / request_phone_change. To change the picture use upload_profile_picture. |
| `update_my_store` | data, logo_path? | admin with `store` | Fully update the store (PUT); admin JWT required. Editable fields: name (required for PUT), phone, address, is_active. id, subdomain, plan, created_at and updated_at are read-only and ignored. Optional logo_path uploads a new logo |
| `update_product` | product_id, data | admin with `catalog` | Fully update a product; admin JWT required. |
| `update_product_image` | product_id, image_id, data | admin with `catalog` | Update product image metadata; admin JWT required. |
| `update_product_review` | review_id, data | customer (own data) | Edit the authenticated user's own review. Allowed JSON fields are rating and comment. Editing can send a review back to pending moderation. |
| `update_product_variant` | product_id, variant_id, data, partial? | admin with `catalog` | Update a variant; PATCH by default or PUT when partial=false; admin JWT required. |
| `update_sale_campaign` **new** | sale_id, data | admin with `catalog` | Admin: change fields of a sale campaign, for example is_active or ends_at. |

## Blocked for the assistant: 42

These exist for other MCP clients but the chat assistant can never call them: logins and passwords, account deletion, card payments and file uploads belong on the website's own pages.

`admin_delete_payment_qr_image`, `admin_reinstate_order`, `admin_upload_payment_qr_image`, `confirm_account_reactivation`, `confirm_email_change`, `confirm_password_change`, `confirm_password_reset`, `confirm_phone_change`, `confirm_set_password`, `create_complaint_with_attachment`, `create_payment_intent`, `delete_my_account`, `disable_two_factor`, `enable_two_factor`, `export_analytics_csv`, `extend_qr_upload_time`, `get_payment_qr_image`, `google_login`, `list_my_sessions`, `login_user`, `logout_user`, `refresh_access_token`, `register_user`, `request_account_reactivation`, `request_email_change`, `request_password_change`, `request_password_reset`, `request_phone_change`, `request_set_password`, `revoke_all_sessions`, `revoke_session`, `send_phone_verification`, `send_verification_email`, `track_customer_behavior`, `two_factor_login_verify`, `upload_product_image`, `upload_profile_picture`, `upload_qr_payment_proof`, `verify_email`, `verify_phone`, `verify_two_factor_setup`
