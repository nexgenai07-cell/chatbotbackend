# Chatbot test report: what was wrong and how it was fixed

Based on your server log, your `run_evals --smoke` output and the source code.

## 1. Most urgent: Redis ran out of requests

Your hosted Redis (Upstash) reached its limit of 500,000 requests. From 09:43 to 10:10 UTC the log shows 371 errors `max requests limit exceeded`:

- 160 live connections crashed, and 4 admin chats.
- Starting a chat, the dashboard and the admin chat list returned error 500 (24 times).

It works again because the server was restarted without `REDIS_URL`.

**Cause.** Every open page asked Redis for news several times a minute, even when nothing happened: about 34,500 requests a day for only three open connections.

**Fixed.** The live connection now waits for news instead of asking, which measured below 2,900 a day for the same three connections. If Redis fails again, the site continues from its own memory and tries Redis again every 30 seconds.

**You need to do:** see step 3 in section 5.

## 2. The five issues

| Issue | Cause | Fix |
|---|---|---|
| 1. Slow answers | One message needed 4 or 5 AI calls in a row: spelling, topic check, choosing a tool, writing, translating. Four invalid Gemini keys were also tried again and again | Greetings, product search, cart, checkout and product forms need no AI call. Spelling is corrected in code. An invalid key is skipped for 6 hours |
| 2. Inconsistent answers | The AI decided the route each time, so the same question could go different ways. The store documents were never loaded on the server | Common requests are recognised by code first and always take the same route. The AI is used for open questions. Documents: step 2 in section 5 |
| 3. "I could not find the data" for a new product | The AI did ask for the missing price and SKU, but the code threw its question away and showed the "not found" text. Nothing was remembered | New step by step forms for products, categories and stock: asks for what is missing, remembers, checks duplicates, shows a preview, runs after "confirm" |
| 4. Greetings | Three separate lists of greetings, each with different spellings. Urdu "السلام علیکم" even returned a product list | One list for both chats, with English, Roman Urdu, Urdu and Arabic spellings |
| 5. Only a checkout link | Placing an order was blocked in the chat, and guests could not change their cart | Cart and checkout work in the chat, for guests and customers |

Also found while testing and fixed: on the full chat page the newest answer stayed below the visible area, so a reply could look missing. The cart icon now updates after a change in the chat.

## 3. What the chatbot can do now

**Guest and customer:** add, change and remove cart items; check out by answering a few questions; place the order after "confirm". Another question in between is answered and the order is not forgotten. If a price changes, the new total is shown and asked again.

**Admin:** create, change and delete products and categories, and change stock, in English or Roman Urdu. Examples: "create a new product", "Rose Mist ki price 200 kam karo", "stock 40 kar do".

**Security did not get weaker.** The role comes from the login. Only admins with the `catalog` permission can change products. The AI itself can not place an order; only the person's own "confirm" does.

**Still on a page:** uploading the payment screenshot, and card details. Card payment is switched off on your checkout page, so the chat offers only QR payment.

## 4. Test results

| Test | Result |
|---|---|
| Automatic tests | 93 of 93 passed |
| Conversation cases (guest, customer, admin, attacks, failures) | 117 of 117 passed; 34 are new |
| AI calls for the same 30 messages | 73 before, 16 now |
| Real browser, with Redis refusing every request | Guest order, customer order and admin product creation worked; first text after about 0.1 to 0.6 seconds |

**Not tested, please check on your server:**

- Real AI models: I have no key, so a simulated model was used. Open questions still depend on your model's speed and quality.
- The product photo upload to Cloudinary. The photo reaches the product API; the last step needs your Cloudinary account. If it fails, the chat says so.
- Real WhatsApp, email and payments.

## 5. What to do on the server

**Step 1.** Back up the database and your `.env` file. Copy the new `backend` files to `/var/www/chatbotbackend` and keep your own `.env`. Then, with the virtual environment active:

```bash
cd /var/www/chatbotbackend
python manage.py migrate
```

**Step 2.** Load the store documents. Without this, delivery and return questions can not be answered:

```bash
python manage.py sync_knowledge
```

**Step 3.** Check these lines in `.env`:

- `REDIS_URL`: leave it empty while only one server process runs, or install Redis on the same server and use `redis://localhost:6379/0`. Do not go back to the plan with the request limit.
- `GEMINI_API_KEYS`: remove the four keys that Google refuses. They end in `b6QA`, `kZeQ`, `dqTw` and `eN5g`.
- `INTERNAL_API_URL=http://127.0.0.1:8100`, because your server runs on port 8100.
- Optional: a stronger model in `NEXGEN_MODEL` and your present small one in `NEXGEN_MODEL_SIMPLE`. This gives better answers to open questions.

**Step 4.** Restart:

```bash
sudo systemctl restart chatbotbackend
```

**Step 5.** Build and publish the new frontend at the same time. The buttons and the cart icon need it.

**Step 6.** Check with a customer's email:

```bash
python manage.py run_evals --smoke --email customer@example.com
```

About your earlier result "Fail: 6": five of these checks expected things your store or that customer does not have (shirts, jeans, an order) or a fixed wording. They now use your own products and orders. The sixth, `delivery_policy`, was real: the documents were not loaded (step 2).
