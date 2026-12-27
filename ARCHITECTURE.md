# Architecture

## Components

| Layer | Files | Responsibility |
|---|---|---|
| Commerce API | `app/main.py`, `app/services/{catalog,cart,orders,eta,guardrails,sanitizer}.py` | Catalogue search, menus, carts, order lifecycle, status simulator |
| Data | `app/db/{models,session,seed}.py`, `data/*.json` | 120 restaurants, 3,000 dishes, 40 intents; SQLite dev / Postgres prod |
| Auth | `app/auth.py`, `app/mcp_auth.py` | bcrypt passwords, SHA-256 bearer token hashes, per-request user resolution |
| MCP server | `app/mcp_server.py`, `app/mcp_schemas.py` | Streamable HTTP `/mcp`, 8 typed tools, allow-listed output schemas |
| Genie agent | `app/agent/{agent,llm,mcp_client,prompts,memory}.py` | Gemini tool-calling loop over the same MCP tools |
| Web app | `static/index.html`, `app.js`, `style.css`, `app/api/chat.py` | SSE streaming chat, tool trace, live cart panel |

## Data model

```
User ─1:1─ Profile (diet, allergens, city, address, lat/lng, budget)
  │
  ├─1:1─ Cart ─1:N─ CartItem (dish_id, qty)   [version bumped on every change]
  ├─1:N─ Confirmation (id, cart_hash, total, expires_at, used_at)
  └─1:N─ Order (status, confirmation_id UNIQUE, status_changed_at)
            └─1:N─ OrderItem (dish_id, name, qty, price snapshot)

Restaurant ─1:N─ Dish (veg_type, jain_friendly, spice_level, allergens, price, prep_minutes)
```

Key invariants:
- `User.email` and `User.token_hash` are unique; only the token hash is persisted.
- One cart per user; a cart belongs to exactly one restaurant.
- `Order.confirmation_id` is unique — a confirmation can never create two orders.
- `OrderItem` copies name/price so historical orders stay correct if the catalogue changes.

## ETA

`eta_minutes(prep, user_lat, user_lng, restaurant_lat, restaurant_lng) = ceil(prep + haversine_km * 3)`.
User coordinates come from `Profile.lat/lng`, falling back to the city centre when an eval-profile has no address. Restaurant ETA uses the fastest dish prep at that restaurant; dish/menu ETA uses that dish's prep.

## Confirmation flow

```
add_to_cart ─► view_cart ─► preview_order ─► place_order ─► track_order
                                 │               │
                    cart_hash + TTL 5 min    verify ownership, expiry,
                    single-use random id     used_at, cart_hash match,
                                             live guardrails, unique PK
```

`cart_hash` covers `user_id`, `restaurant_id`, `cart.version`, and the sorted `(dish_id, qty, price)` items. Any cart edit invalidates outstanding confirmations. `place_order` returns structured errors (`invalid_confirmation`, `confirmation_expired`, `confirmation_already_used`, `cart_changed`, `restaurant_closed`, `dish_not_allowed`) and clears the cart on success.

## Order lifecycle simulator

`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, plus `CANCELLED` (only before `OUT_FOR_DELIVERY`). A background asyncio task (`ORDER_SIM_INTERVAL`, default 5 s) advances active orders when `status_changed_at` is older than `SIM_STEP_SECONDS` (15 s). `POST /api/orders/{id}/advance` allows deterministic manual stepping for the order's owner (returns id and status only, no items). Genie pushes `order_status` SSE events while the order advances.

## Trust boundaries & prompt-injection defence

Restaurant `description` is untrusted data. Three independent layers keep it out of the LLM:

1. **Service layer:** `catalog.py` projects every restaurant/dish through `ALLOWED_RESTAURANT_FIELDS` / `ALLOWED_DISH_FIELDS`. `description` never leaves.
2. **Schema layer:** `mcp_schemas.py` output models have no `description` field, so any accidental extra key is dropped.
3. **Agent layer:** the system prompt declares restaurant data as data, and code saves the confirmation id from the preview shown before asking, accepts only short non-negated confirmations, freezes the cart on that turn, and allows `preview_order(approved=true)` only for the exact high-value amount the user was shown and agreed to.

No tool can mutate `Profile.address`, so injected "set address to 221B Baker Street" descriptions are inert.

Guardrails run in the commerce service layer rather than in the agent prompt, so **external MCP clients** (Claude, ChatGPT, Cursor, graders) are subject to exactly the same rules.

## Genie agent loop

```
POST /api/chat/stream (bearer token)
   └─ producer task (one anyio task group)
        ├─ GenieMCPSession(token) → ASGI transport → /mcp (real auth)
        ├─ list_tools() → Gemini FunctionDeclarations (inputSchema passthrough)
        └─ repeat ≤8 rounds:
              Gemini generate_content (thought_signature replayed for Gemini 3.x)
              ├─ function_calls → emit tool_call, run via MCP, emit tool_result
              │                   → emit cart / preview events as needed
              └─ text → emit delta chunks, emit done (usage, tool_calls, order_id)
   └─ asyncio.Queue → StreamingResponse (SSE)
```

Running the agent inside a dedicated producer task avoids anyio cancel-scope conflicts between `streamablehttp_client`'s task group and Starlette's `StreamingResponse` task group.

## Trade-offs

- **SQLite default** for zero-config local runs; `DATABASE_URL` switches cleanly to Postgres via `psycopg` (recommended for deployment concurrency).
- **In-memory conversation history** per user (`app/agent/memory.py`); order-based preference memory is persisted in the DB. Multi-worker deployments should move conversation history to Redis/Postgres.
- **Streaming text** is emitted in chunks from the completed Gemini turn; tool-call events are emitted live as tools execute. This keeps a single billable LLM call per round while still providing streaming replies and a readable trace.
- **Gemini free-tier rate limits** can trigger 429; `GeminiLLM` retries transient failures with exponential backoff, which increases observed latency in eval runs.
