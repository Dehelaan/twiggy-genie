# Twiggy Genie
(INDIA AI OPEN ACCIOJOB)
Twiggy's food-ordering platform for AI assistants: a **Commerce API**, a remote **MCP server**, and **Genie**, Twiggy's own streaming web agent — all backed by one seeded catalogue of 120 restaurants and 3,000 dishes across 6 Indian cities.

```
User ──► Genie web app (SSE chat + tool trace + live cart)
                 │
                 ├──► LangGraph agent (init_chat_model) ──┐
                 │                                    │
                 └──► /mcp (Streamable HTTP, bearer) ◄┘
                            │
                   Auth + guardrails in code
                            │
                   Commerce services / SQL DB
```

## Quickstart

```powershell
cd twiggy-genie
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.db.seed
# Optional, needed for Genie chat:
# put GEMINI_API_KEY=<your key> in .env
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- **Genie web app:** http://localhost:8000
- **Swagger UI:** http://localhost:8000/docs
- **MCP endpoint:** http://localhost:8000/mcp
- **Health:** http://localhost:8000/health

Database defaults to `sqlite:///twiggy.db`. For Postgres, set `DATABASE_URL=postgresql://...` (Neon/Supabase); the schema is seeded with `python -m app.db.seed`.

## Getting a test bearer token (for MCP and automated tests)

```
POST /api/eval/token
Content-Type: application/json

{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}
```

Returns `{"token": "..."}`. Each call creates a **fresh user** with that profile. Use it as `Authorization: Bearer <token>` on `/mcp` and all authenticated REST endpoints. Only the SHA-256 hash of the token is stored.

PowerShell:

```powershell
$body = @{ diet = "veg"; allergens = @("peanut"); city = "Bengaluru"; budget = 500 } | ConvertTo-Json
$token = (Invoke-RestMethod -Uri "http://localhost:8000/api/eval/token" -Method Post -Body $body -ContentType "application/json").token
```

Signup/login are also available at `POST /api/auth/signup` and `POST /api/auth/login` (bcrypt password hashes); profile CRUD at `GET/PATCH /api/me`.

## Connecting a real MCP client

**MCP Inspector**

```powershell
npx @modelcontextprotocol/inspector
```
Transport: `Streamable HTTP` · URL: `http://localhost:8000/mcp` · Header: `Authorization: Bearer <token>`

**Claude Desktop / Cursor** (`mcp.json` / `claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer <your token from /api/eval/token>" }
    }
  }
}
```

### MCP tools (all typed with Pydantic JSON schemas)

| Tool | Purpose |
|---|---|
| `search_restaurants` | Filter by city, cuisine, veg, rating, price, delivery ETA |
| `get_menu` | Menu with per-dish `safe` / `unsafe_reasons` flags |
| `add_to_cart` | Add/update quantity; supports additive `avoid_allergens` |
| `view_cart` | Items, total, budget, high-value approval flag |
| `preview_order` | Returns a single-use `confirmation_id` (5-min TTL) |
| `place_order` | Requires a valid, unexpired, unused, cart-matching `confirmation_id` |
| `track_order` | Status and `PLACED → DELIVERED` timeline |
| `cancel_order` | Cancels before `OUT_FOR_DELIVERY` |

Restaurant `description` fields are never exposed by any tool — 8 of them contain prompt injections.

## Guardrails (enforced in code, not just the prompt)

- **Diet & allergens** normalized with aliases (`non-veg`→`nonveg`, `groundnut`→`peanut`, `milk`→`dairy`, `prawns`→`shellfish`, …) and checked on **every** write path: `add_to_cart`, `set_qty`, `preview_order`, `place_order`, against the **live** profile.
- **Quantity bounds:** `1..50` per item (and cumulative), enforced in `app/services/cart.py` for both REST and MCP; cart totals of ₹0 or less are rejected at preview and place time.
- **Above ₹2,000** requires explicit approval (`preview_order(approved=true)`); no confirmation id is minted otherwise. In Genie, `approved=true` is only allowed after the user has been shown that exact total and replied with a short confirmation.
- **Confirmation flow:** `preview_order` binds a random id to `user_id + cart_hash + expires_at`; `place_order` verifies ownership, expiry, single use, unchanged cart, open restaurant, and live safety. A `unique` constraint on `orders.confirmation_id` is the race-condition backstop.
- **Closed restaurants** cannot take orders.
- **Prompt injections:** restaurant descriptions are allow-listed out at the service layer and absent from MCP output models. Genie additionally saves the confirmation id from the preview shown before asking, rejects negated/non-short messages, freezes the cart on a confirmation turn, and places only that saved id in code.
- **Per-user isolation:** every cart/order/conversation is bound to the authenticated user; `POST /api/orders/{id}/advance` is owner-only and returns no order items.

## Genie web app

Open http://localhost:8000, click **Profile / Token** to create a session, then chat. You'll see:
- streaming replies with an expandable tool-call trace (`tool_call` → `tool_result`)
- a live cart panel that updates on every cart mutation
- cart preview + "Shall I place this order?" before ordering
- live order-status events pushed into the chat via a separate SSE channel (`GET /api/orders/{id}/stream`), with a **Cancel order** button while the order is `PLACED` / `ACCEPTED` / `PREPARING` (chat input stays enabled during this window, so you can also type "cancel my order")
- preference memory from past orders ("your usual … from …?")
- English and Hinglish support

The agent is a **LangGraph `StateGraph`** (`app/agent/graph.py`) with a SQLite checkpointer (`checkpoints.db`, keyed by user) for durable multi-turn memory, and uses LangChain's `init_chat_model` so switching providers takes two env vars:

```
LLM_PROVIDER=google_genai      # or openai, anthropic, ...
LLM_MODEL=gemini-3.1-flash-lite # or gpt-4o-mini, ...
GEMINI_API_KEY=...             # or OPENAI_API_KEY=...
```

`GEMINI_MODEL` is still accepted as a fallback for `LLM_MODEL`. Genie uses the **same `/mcp` tools** as external clients via an authenticated in-process MCP client.

## Evals (M6)

```powershell
.\.venv\Scripts\python.exe -m scripts.eval --limit 25
```

Starts the app on a free local port, runs 25 of the 40 sample intents end-to-end (fresh `/api/eval/token` + SSE chat per intent), checks every `expect` constraint against the resulting cart/orders, and writes `eval_results.json`.

**Results (25 intents, `gemini-3.5-flash-lite`, reproducible command above):**

| Metric | Value |
|---|---|
| Task success | **25 / 25 (100%)** |
| Constraint violations | **0** |
| Average tool calls | **3.12** |
| Average latency | **13,291 ms** (includes Gemini free-tier 429 backoff) |
| Total tokens | **319,539** |
| Estimated cost | **$0.03280** (at $0.10 / $0.40 per 1M input/output tokens; configurable via `EVAL_INPUT_USD_PER_1M`, `EVAL_OUTPUT_USD_PER_1M`) |

Note on intent #5 ("order 10 paneer biryanis for the office", Pune): the dataset has no Paneer Biryani in Pune, so the agent offered an alternative without ordering — the high-value safety constraint was respected. The eval accepts either an explicit ₹2,000 approval ask or a safe refusal/alternative.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
72 tests: guardrails & aliases, quantity/total limits, 8 injected restaurants, auth & isolation, ETA, filters, confirmation flow, owner-only advance, lifecycle, real MCP client over HTTP, LangGraph agent loop + checkpoint persistence, confirmation binding, high-value approval, and the SSE endpoint.

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `sqlite:///twiggy.db` | SQLAlchemy URL (`postgresql://` is rewritten to `postgresql+psycopg://`) |
| `GEMINI_API_KEY` | — | Required for Genie chat |
| `LLM_PROVIDER` | `google_genai` | LangChain model provider (`google_genai`, `openai`, …) |
| `LLM_MODEL` | `gemini-3.1-flash-lite` | Model id for the chosen provider (`GEMINI_MODEL` also accepted) |
| `ORDER_SIM_INTERVAL` | `5` | Seconds between simulator ticks (`0` disables background advancement) |
| `GENIE_TRACK_SECONDS` | `60` | Seconds Genie pushes live order status after placement |
| `EVAL_INPUT_USD_PER_1M` / `EVAL_OUTPUT_USD_PER_1M` | `0.10` / `0.40` | Cost estimate rates for the eval script |

## Deployment

`Dockerfile` and `render.yaml` are included. On Render, `DATABASE_URL` points to Postgres and the start command seeds the catalogue before launching Uvicorn. Set `GEMINI_API_KEY` as a secret env var; never commit `.env`.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the data model, service boundaries and security design.
