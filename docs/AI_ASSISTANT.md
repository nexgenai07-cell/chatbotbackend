# AI assistant: how it works and how to run it

1. [Overview](#1-overview) 2. [Install](#2-install) 3. [Settings](#3-settings) 4. [Database](#4-database-changes)
5. [Documents](#5-documents-rag) 6. [Roles and permissions](#6-roles-and-permissions) 7. [Approval](#7-approval-before-data-leaves-the-store)
8. [Cache and models](#8-cache-and-model-choice) 9. [Logs, cost, evaluation](#9-logs-cost-and-evaluation) 10. [API](#10-api)
11. [Testing](#11-testing) 12. [Deployment](#12-deployment) 13. [Known limits](#13-known-limits)

Other files here: `MCP_TOOLS.md` (every tool), `EVALUATION_REPORT.md` (last run), `CHANGED_FILES.md`.

## 1. Overview

```mermaid
flowchart TD
  U[Guest / Customer / Admin] --> FE[React chat]
  FE -->|WebSocket + login token| ID["Layer 4: identity from the server"]
  ID --> G1["Layer 5: input guard, rate limit"]
  G1 --> INT[Intent]
  INT -->|policy question| C{"Layer 6: cached policy answer?"}
  C -->|yes| OUT
  C -->|no| RAG["Layer 2: documents this role may read"]
  INT -->|other| R["Layer 6: model router"]
  RAG --> R
  R --> A["Layer 1: prompt for guest / customer / admin"]
  A -->|asks for a tool| P["Layer 4: permission check in code"]
  P -->|denied| A
  P -->|read| T["Layer 3: MCP tools"]
  P -->|change| CF[Preview, then confirm]
  P -->|data leaves the store| AP["Layer 5: approval by an admin"]
  CF --> T
  AP --> T
  T --> API["REST API: checks the user again"]
  API --> A
  A --> G2["Layer 5: output guard"]
  G2 --> OUT[Answer]
  ID & P & T & R & AP & OUT -.-> LOG["Layer 7: trace, cost, audit log"]
```

The model only asks for a tool. Code decides whether it runs.

| Layer | Code (`apps/ai/`) |
|---|---|
| 1 Prompts | `multi_agent/prompts.py`; sales behaviour in `multi_agent/shop_assistant.py` |
| 2 Documents | `rag/` (extract, index, embeddings, search, answer), `multi_agent/documents.py` |
| 3 Tools | `ecommerce_tools/mcp_server/`, called through `multi_agent/tool_runner.py` |
| 4 Permissions | `authz.py` |
| 5 Guardrails, approval | `multi_agent/guardrails.py`, `privacy.py`, `sensitive.py`, `disclosure.py`, `actions.py` |
| 6 Cache, router | `multi_agent/reply_cache.py`, `multi_agent/router.py`, `multi_agent/model_prices.json` |
| Actions without a model | `multi_agent/cart_manage.py`, `checkout.py` (customers), `admin_forms.py` (products, categories, stock) |
| Redis outage | `core/resilience.py` |
| 7 Logs, evaluation | `multi_agent/observe.py`, `evals/`, `assistant_views.py` (monitoring) |

A customer message goes through `multi_agent/pipeline.py`; an admin message through `admin_consumers.py`.

## 2. Install

You need Python 3.13, Node 20 or newer, PostgreSQL and Redis.

Backend, inside `backend/`:

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # fill it in, see section 3
python manage.py migrate
python manage.py sync_knowledge
daphne -b 0.0.0.0 -p 8000 core.asgi:application
```

On Windows (PowerShell) the same steps are:

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python manage.py migrate
python manage.py sync_knowledge
daphne -b 127.0.0.1 -p 8000 core.asgi:application
```

If you already have a working `backend/.env` from the older version, copy that file instead and add the new assistant settings from
`.env.example`. `SECRET_KEY` needs at least 32 characters, and the database must accept SSL connections. Without Redis on your
computer, leave `REDIS_URL` empty.

On a new, empty database also run `python manage.py seed_store` after `migrate`. It creates the first store and admin; the chat can
not start without a store. Set `SUPERADMIN_EMAIL` and
`SUPERADMIN_PASSWORD` first; without them it uses a password that is written in the source code.

Frontend, inside `frontend/`. First set `VITE_API_BASE_URL` in `frontend/.env`: it holds the address of your live server, so for a
local test change it to `http://127.0.0.1:8000`.

```bash
npm ci
npm run dev                       # or: npm run build
```

## 3. Settings

`.env.example` lists every setting with a short note. The ones that decide how the assistant behaves:

| Setting | Meaning |
|---|---|
| `MULTI_AGENT_ENABLED=1` | Must be 1, otherwise the assistant is off |
| `NEXGEN_API_KEY`, `NEXGEN_MODEL` | The paid model. **Without it customers and admins get almost no model answers**, because their data may not go to the free providers |
| `AI_PRIVATE_PROVIDERS` | Providers that may see customer and admin data. Default `nexgen` |
| `GEMINI_API_KEYS`, `GROQ_API_KEYS` | Optional. Public product and policy questions; Gemini also gives document search by meaning |
| `REDIS_URL` | Shared memory for confirmations, cache and live chat. Needed when more than one server process runs; one process also works without it. If Redis fails, the site goes on from memory and tries again every 30 seconds |
| `AI_CHECKOUT_PAYMENTS` | Payment methods offered in the chat checkout. Default `qr`, because card payment is switched off on your checkout page. `qr,stripe` when you switch it on |
| `INTERNAL_API_URL` | The address where this server reaches itself; the port must match |

## 4. Database changes

Two migrations, both only add: `ai/0008_assistant_layers` and `ai/0009_pgvector_and_scopes`.

| Table | For |
|---|---|
| `KnowledgeDocument` (extended), `KnowledgeChunk` | Documents and their sections, with access level and embedding |
| `AIActionRequest` | Changes waiting for a confirmation and approval requests |
| `AITrace` | One row per message: route, model, tools, permission decisions, sources, tokens, cost, time |
| `AIEvalRun` | Evaluation results |
| Groups `ai_catalog`, `ai_orders`, ... | Admin permissions, see section 6 |

`0009` tries to switch on the `vector` extension. If the database does not allow it, the migration still succeeds and the
search compares embeddings in Python. After installing pgvector later: `python manage.py enable_pgvector`.

## 5. Documents (RAG)

Load them on the admin page **AI Assistant > Documents**, or as files:

```bash
python manage.py sync_knowledge
python manage.py sync_knowledge --file policy.pdf --title "Return policy" --access public --pages 3-5
python manage.py sync_knowledge --reindex
```

- Formats: PDF, DOCX, MD, TXT, up to 15 MB. Only the extracted text is stored.
- The folder decides who may read it: `knowledge/public` (everyone), `knowledge/customer` (logged in), `knowledge/admin`.
  An upload without a choice is for admins only.
- Text is split by heading. Search combines word search and, with a Gemini key, search by meaning. The role filter is part of
  the database query, so a guest search never touches an admin section.
- An answer names its source. If the documents do not cover the question, the assistant says so. If two documents differ, it
  shows both and refers to support.
- The same title again replaces the old version, builds the sections again and clears cached policy answers.
- Text inside a document is treated as data. Instructions hidden in it are not followed.
- Run `--reindex` after adding a Gemini key or changing the embedding model.

**Please read `knowledge/public/store-policies-and-faq.md`.** It was taken from your knowledge base and is what customers are told.
The full knowledge base and the tool guides are admin-only.

## 6. Roles and permissions

The role comes from the user record on the server, never from the message or the model.

| | Guest | Customer | Admin |
|---|---|---|---|
| Products, prices, stock, public policies | yes | yes | yes |
| Own cart, placing an order | own only | own only | no |
| Own orders, returns, complaints | no | own only | with admin tools |
| Products, stock, prices | no | no | `catalog`, with confirmation |
| All orders and returns | no | no | `orders` |
| Customers, complaints | no | no | `customers` |
| Reports, internal documents | no | no | `reports` |
| Payments, refunds | no | no | `payments` |
| Store settings, documents, monitoring, audit log | no | no | `store` |
| Ask for or approve sending data outside | no | no | `disclosure` |

An admin **without any `ai_...` group has all of them**, so existing admins keep working. To limit an admin, add them to one or
more of the groups in Django admin (`ai_catalog`, `ai_orders`, ...). These limits cover the assistant and its page. They do not
change the other admin pages or the REST API.

Someone else's order gets the same answer as an order that does not exist.

### What the assistant does itself

Greetings, product search, cart, checkout and the product forms need no model call, so they answer at once and always the same way.

| Who | Example | What happens |
|---|---|---|
| Guest, customer | "add 2 Rose Mist to my cart", "quantity 3 kar do", "remove Rose Mist" | The cart changes; removing asks for "confirm" |
| Guest, customer | "checkout" | Asks for what is missing (name, email, phone, address, delivery), shows the total, orders after "confirm" |
| Admin (`catalog`) | "create a new product" | Asks for name, price, purchase price and SKU, checks duplicates, shows a preview, creates after "confirm". A photo can be attached |
| Admin (`catalog`) | "Rose Mist ki price 200 kam karo", "stock 40 kar do", "category Shoes ka naam Footwear kar do", "delete product ..." | Preview with old and new value, then "confirm" |

If a price changes before "confirm", the new total is shown and asked again. The payment screenshot is still uploaded on the order page.

## 7. Approval before data leaves the store

Covered: WhatsApp messages with sensitive content or to a number that is not the customer's own, exports with customer, order or
business data, and changing where a guest order's mail goes.

1. The code finds the kind of data, the recipient and the reason. Passwords, keys and card numbers are refused outright.
2. The admin confirms. That only creates a request; nothing is sent.
3. Another admin with the `disclosure` permission opens **AI Assistant > Approvals** and approves or rejects. If there is no other
   admin, the same admin enters their password.
4. Before sending, permission, recipient and content are checked again. Any difference stops it.
5. An approved export is downloaded once, by the admin who asked. Requests expire after `AI_APPROVAL_HOURS`.

Writing "approved" in a chat, message or document never counts. Every step is in the audit log.

## 8. Cache and model choice

Only policy answers are cached, separately for each access level, and they are cleared when a document changes. Prices, stock, orders and
anything about a person are read live every time.

Small jobs (sorting, spelling, translating) use `NEXGEN_MODEL_SIMPLE` or the free models; comparisons, advice, reports and admin work
use `NEXGEN_MODEL`. When a model fails, the next one in the list is tried, within `AI_TURN_SECONDS`. When none answers, product search,
policy answers and a customer's own orders still work without a model.

## 9. Logs, cost and evaluation

**AI Assistant > Monitoring** shows messages, time, cost, refusals and messages without a good answer. In the terminal:

```bash
python manage.py ai_report
python manage.py ai_report --errors
python manage.py ai_report --id TRACE_ID
```

Passwords, keys and card numbers are removed before a trace is saved. Prices per model are in `model_prices.json`; check them against your
provider's price list, or set `AI_PRICES`.

```bash
python manage.py run_evals                       # simulated models, no cost
python manage.py run_evals --live --label v2     # your real models; costs money
python manage.py run_evals --smoke --email customer@example.com
```

`run_evals` uses a throwaway test database, so the database user must be allowed to create one. The command fails when a critical case
fails or when a case that passed last time fails now. Put it before the release step. `--smoke` runs a few questions against the real
data; it uses your own product names and needs model keys.

## 10. API

All paths start with `/api/v1/chat/`. New or changed:

| Method and path | Who | Purpose |
|---|---|---|
| `POST admin/action/<id>/confirm/`, `.../cancel/` | the admin who asked | Answer `{status, message, message_id}`; status is executed, failed, cancelled or expired. `410` when too late |
| `GET admin/approvals/?status=&page=` | `disclosure` | Requests |
| `POST admin/approvals/<id>/approve/`, `.../reject/` | `disclosure` | Body `{password?, note?}`. Errors carry `code`: `SECOND_ADMIN_REQUIRED`, `WRONG_PASSWORD`, `NOT_PENDING` |
| `POST admin/approvals/<id>/download/` | the admin who asked | The approved CSV, once |
| `GET, POST admin/knowledge/` | `store` | List, upload (`file`, `title`, `access_level`) |
| `GET, PATCH, DELETE admin/knowledge/<id>/` | `store` | `title`, `access_level`, `is_active` |
| `POST admin/knowledge/<id>/reindex/` | `store` | Build the sections again |
| `GET knowledge/search/?q=` | everyone, own level only | Sections |
| `GET admin/monitoring/?days=` | `store` | Numbers for the Monitoring tab |
| `POST, DELETE message/<id>/feedback/` | owner of the chat | Guests send `session_key` in the body |

WebSockets: `/ws/chat/<key>/?token=` (customer), `/ws/chat/<key>/?cart_session=` (guest), `/ws/admin-chat/<key>/?token=`. A customer's
chat opens only with that customer's token. Close codes: `4401` login expired, `4403` not yours, `4404` not found.

## 11. Testing

```bash
python manage.py test apps
python manage.py run_evals
```

In `frontend/`: `npm run lint` and `npm run build`.

## 12. Deployment

1. Back up the database.
2. Set the new settings (section 3).
3. Run `python manage.py run_evals` on a test or staging machine. Do not release when it fails.
4. Deploy the backend. `Procfile` starts Daphne and runs the migrations. The chat needs WebSockets, so a host that only runs WSGI
   (the `vercel.json` setup) can not serve it.
5. Once: `python manage.py sync_knowledge`.
6. Build and deploy the frontend **at the same time**: an old frontend sends no login token, so logged-in customers could not open
   their chat.
7. If your own domain is not in `ALLOWED_HOSTS` in `production.py`, add it with `EXTRA_ALLOWED_HOSTS`.
8. Set `CORS_ALLOWED_ORIGINS` to your shop's address and `CORS_ALLOW_ALL_ORIGINS=False`.
9. Check as guest, customer and admin, then look at the Monitoring tab.

## 13. Known limits

- In the chat only QR payment is offered; card details can not be entered there.
- Tested with simulated models, not with real ones. Answer quality has to be measured with `run_evals --live` and your key.
- Not tested against the real services: WhatsApp, Stripe, Cloudinary and Gemini document search.
- There is no incoming email in this project and no function to send free-text email, so the assistant can not read or write email.
- Searching for a product by photo is not available.
- The login token travels in the WebSocket address, as it already did for admins. Keep these addresses out of proxy logs.
- Fixed texts in the admin chat are Roman Urdu and are translated by the model; without a model some stay in Roman Urdu.
