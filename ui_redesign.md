# Redesign the Genie web UI

You are working in the `twiggy-genie` repo. Genie is the chat agent of Twiggy, a food delivery app in 6 Indian cities. The backend works and passes its tests. The UI looks like a developer console, and I want it to feel like a food ordering product that people would trust with an order.

Rebuild the frontend. Before you write code, read `static/index.html`, `static/style.css`, `static/app.js`, `app/api/chat.py`, `app/agent/graph.py` and the routes in `app/main.py`.

## 1. Hard limits

- Change files inside `static/` only. Do not touch `app/`, `tests/`, `scripts/`, `data/`, the Dockerfile or any API contract. Automated tests use `/api/eval/token` and `/mcp`.
- Keep plain HTML, CSS and JavaScript with no build step. FastAPI serves `static/index.html` at `/` and the files at `/static/...`. You may split `app.js` into ES modules.
- Keep escaping all model and API text before it goes into the page.
- Never display a restaurant `description`. Some contain prompt injections.
- Never invent data. The dataset has no food photos, discounts, delivery fees, taxes, reviews or driver details, so show none of these. Do not use stock photos or emoji as a substitute for photos.
- If something seems to need a backend change, stop and list it for me instead of making it.

## 2. What is wrong today

1. The first screen says "No session yet" beside a red dot, with a disabled input and a "Profile / Token" button. Users see "MCP bearer token" before they see food.
2. There is no sign-up or log-in screen, although the API has both. Every "session" creates a throwaway user, and the profile cannot be edited.
3. Cart, Profile and Processing are three equal grey cards. The cart should dominate, and the tool log should not compete with it.
4. The order proposal is a paragraph of text. The user has to type "yes".
5. The cart is read-only, with no quantity or remove controls.
6. Order tracking is one line: "Order #1 → PLACED".
7. Below 800px the whole side panel is hidden, so phone users have no cart.
8. After sending, an empty bubble sits there for about 13 seconds. The header also switches to "No session yet" while Genie is replying.
9. Users see raw values: `R002`, `D2114`, `nonveg`, `tree_nut`, `OUT_FOR_DELIVERY`, token counts and Python exception text.
10. Errors use browser `alert()`.
11. Reloading the page empties the chat, although the agent still remembers it.

## 3. Design direction

**Idea: the order ticket.** Indian kitchens run on a printed order ticket. Make it the one memorable object in this UI. The same ticket starts as the cart, becomes the thing you confirm, then becomes the live tracker. It keeps its shape and position while its state changes. Everything around it stays quiet.

**Colour** (light theme only, flat colour, no gradients):

| Token | Hex | Use |
|---|---|---|
| `--ground` | `#F4F3F6` | page background |
| `--surface` | `#FFFFFF` | ticket, inputs |
| `--ink` | `#2A1533` | main text |
| `--ink-soft` | `#6A5F70` | secondary text |
| `--brinjal` | `#4B1D5E` | header, user messages, selected states |
| `--haldi` | `#F5B81C` | the single main action on screen, with `--ink` text |
| `--veg` | `#0B7A34` | veg mark and completed steps |
| `--nonveg` | `#9A3412` | non-veg mark |
| `--error` | `#B3261E` | errors and safety warnings |

Use haldi on one action per screen. If two things are yellow, one of them is wrong.

**Type:** Anek Latin (Google Fonts, variable), with a system sans-serif fallback. Use its width and weight range for hierarchy: semi-expanded bold for the ticket total and headings, regular for everything else. Body 16px, secondary text 14px, nothing below 13px. Use tabular numbers for prices. Check that `₹` renders well.

**Shape:** the ticket has nearly square corners and a perforated top edge drawn in CSS. Controls have a small radius. Separate content with space and hairlines rather than putting every block in its own card.

**Food marks:** use the marks Indians already read on packaging, drawn as inline SVG with a text label for screen readers.
- Veg: green outlined square with a green dot
- Non-veg: brown outlined square with a brown triangle
- Egg: the square with a dot in a darker haldi, plus the word "Egg"
- Spice level 0 to 5: a small five-step meter with a label such as "Spice 4 of 5"

**Motion:** only in response to something that happened, such as a line added to the ticket or a status step completing. 150 to 250ms. Respect `prefers-reduced-motion`.

**Avoid:** dark theme with neon accents, purple-blue AI gradients, sparkle icons, glass effects, identical rounded cards everywhere, all-caps labels, and copying the look or colours of Swiggy or Zomato.

## 4. Layout

Desktop, 1024px and wider:

```
+----------------------------------------------------------------+
| Genie by Twiggy        Deliver to Bengaluru   Orders   Account |
+--------------------------------------+-------------------------+
| Conversation, left aligned,          |  /\/\/\/\/\/\/\/\/\/\   |
| max 680px reading width              |  ORDER TICKET           |
|                                      |  Sweet Corner 85        |
|                 [user message]       |  [v] Mysore Masala Dosa |
|                                      |      - 1 +         ₹272 |
| Genie's reply, no bubble box         |                         |
| > Checked 11 restaurants             |  Total             ₹272 |
|                                      |  About 20 min           |
|                                      |  [ Place order, ₹272 ]  |
| Veg | No peanut | Budget ₹500  Edit  |                         |
| [ Tell Genie what you feel like ]    |                         |
+--------------------------------------+-------------------------+
```

- The ticket column is about 380px wide and stays in view while the chat scrolls.
- The line above the input shows the rules Genie is following. This is the trust signal of the product, so keep it visible. "Edit" opens the profile.
- Profile and tool activity no longer have panels of their own.

Phone, below 768px: the chat fills the screen. A bar above the input shows "2 items, ₹544" and opens the ticket as a bottom sheet. Hide the bar when the cart is empty and no order is active. While an order is active it shows the status. Handle safe-area insets and the on-screen keyboard. Between 768px and 1023px, use a narrower ticket column or the sheet, whichever stays readable.

## 5. Screens and states

### 5.1 First visit
- One screen: what Genie does in a sentence, a few example requests, and the start of onboarding. No technical words.
- Ask for diet, allergens, city and budget first, then email and password, with "Try without an account" beside account creation and a "Log in" link.
- Diet: four large choices using the food marks (Veg, Jain, Eggetarian, Non-veg).
- Allergens: toggle chips, not a text field. Exactly these: Dairy, Gluten, Soy, Peanut, Tree nuts, Egg, Shellfish. Send `dairy, gluten, soy, peanut, tree_nut, egg, shellfish`.
- City: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. Address is a text field.
- Guest: `POST /api/eval/token`. Account: `POST /api/auth/signup` (password of at least 6 characters; 409 means the email is taken). Log in: `POST /api/auth/login`.
- If the user typed or tapped a request before onboarding, send it automatically afterwards.

### 5.2 Empty chat
- A short greeting and 4 example requests that fit the profile. Never suggest chicken to a veg user.
- If `GET /api/orders` returns past orders, offer the latest as "Your usual from {restaurant}?" and send that as a message when tapped.

### 5.3 While Genie is working
- Show a working state immediately after sending. `tool_call` and `tool_result` events arrive together, after each tool has finished, so before the first event show "Looking for options" and then list each completed step.
- Keep the rest of the page unchanged. Only the send button changes state, and the user can keep typing.
- Once the reply arrives, collapse the steps to one line under it, such as "Checked 11 restaurants and 2 menus", which expands to the full trace.
- Expanded steps use plain language with restaurant and dish names. Build the text from `name`, `args` and `result`, because the supplied `label` contains raw ids. Map ids to names using earlier results in the same conversation.
- Show blocked steps clearly, because they prove the guardrails work: "Skipped Pad Thai: contains peanut".
- Put raw arguments, results and token usage behind a "Technical details" control inside the expanded trace.

### 5.4 Ticket as cart
- Show restaurant, food mark, name, quantity stepper, line total, remove, and "Clear". Then total, ETA (highest `eta_minutes` among items) and budget state.
- Quantity: `PATCH /api/cart/items/{dish_id}` with `{"qty": n}`. Remove: `DELETE /api/cart/items/{dish_id}`. Clear: `DELETE /api/cart`. Update immediately and roll back if the call fails.
- `over_budget`: "₹120 over your ₹500 budget". Informative, not blocking.
- `safe: false`: a clear warning on that line with the reason in words, and the order button disabled until it is removed.
- `restaurant_switched: true`: tell the user that the earlier restaurant's items were removed.
- `restaurant_is_open: false`: say the restaurant is closed and disable ordering.
- Empty: one line inviting a request.

### 5.5 Ticket as confirmation
This is the most important moment in the product.

- When a turn ends (`done`) with an unplaced, non-empty cart that changed in that turn, move the ticket into its confirm state: heading "Ready to order?", items, total, ETA, address or city, and the diet and allergens respected.
- Do not wait for the `preview` event. The agent normally calls `preview_order` only after the user says yes. Use the `cart` event and `GET /api/cart`.
- Main button: "Place order, ₹272". It sends the chat message `yes, place the order`, so the agent's own confirmation gate still applies. Never call `/api/orders/place` directly.
- When `needs_approval` is true (above ₹2,000), add a separate step: the amount in large type, a checkbox reading "I approve ₹2,400 for this order", and the button enabled only when it is checked. It sends `Yes, I approve ₹2,400. Place the order.`
- The secondary action "Keep editing" is local only and sends no message. The backend treats any message containing words like "yes" or "place it" as approval, even "don't place it", so no other button may send those words.
- While placing, show progress and prevent a second press. If the turn ends with no `order_id`, return to the confirm state and show the reason.
- Typing "yes" must keep working.

### 5.6 Ticket as tracker
- Five steps with these labels: Order placed, Accepted, Preparing, On the way, Delivered. Show the current step, ETA, restaurant, items and total.
- Follow `GET /api/orders/{id}/stream`. It closes at `OUT_FOR_DELIVERY` or after 60 seconds, so when it ends, poll `GET /api/orders/{id}` every 5 seconds until `DELIVERED` or `CANCELLED`.
- On page load, resume any order that is not finished, including `OUT_FOR_DELIVERY`.
- "Cancel order" shows only for `PLACED`, `ACCEPTED` and `PREPARING`, with an inline confirmation. It calls `POST /api/orders/{id}/cancel`. For `too_late_to_cancel`, explain that the food is already on its way.
- A cancelled order has its own state. Its timeline comes back with every step false, so do not draw it as "not started".
- Also update the ticket when the user cancels or tracks by chat (`tool_result` for `cancel_order` and `track_order`, under `result.order`).
- If the user starts a new cart during an active order, keep the order visible as a compact strip above the ticket.

### 5.7 Orders
A list of past orders from `GET /api/orders` with status, restaurant, items, total and date. "Order again" sends a chat message asking for the same dishes from the same restaurant.

### 5.8 Account
- Edit diet, allergens, city, address and budget with `PATCH /api/me`. Do not create a new user.
- When the city changes, also send that city's centre as `lat` and `lng`. Without them the ETA is calculated from the old city and becomes thousands of minutes. Centres: Bengaluru 12.9716, 77.5946; Mumbai 19.0760, 72.8777; Delhi 28.6139, 77.2090; Hyderabad 17.3850, 78.4867; Chennai 13.0827, 80.2707; Pune 18.5204, 73.8567.
- After a change, reload the cart, because items may now be unsafe.
- "Connect another assistant" section: the MCP address (`{origin}/mcp`), the token masked with show and copy buttons, and a copyable config for Claude or Cursor. Note that logging in again replaces the token and disconnects other assistants. This is the only place the words "MCP" and "token" appear outside "Technical details".
- Log out clears local data. Warn guests that they cannot get back in.

### 5.9 Errors and reloads
- No `alert()`. Show errors where they happened, with what to do next and a "Try again" button for failed messages.
- Never show exception text from `error` events. Show "Genie could not finish that. Your cart is unchanged since the last update." and keep the raw text in "Technical details".
- An expired token (401) returns the user to log in with a one-line explanation.
- Turn backend codes into sentences: `dish_not_allowed`, `restaurant_closed`, `cart_changed`, `confirmation_expired`, `high_value_requires_approval`, `too_late_to_cancel`. Reasons look like `not_vegetarian`, `not_jain_friendly_or_vegetarian`, `not_eggetarian` and `allergen:peanut,dairy`.
- `/api/chat/history` currently returns nothing, so save the last 30 messages in `localStorage` per `user_id` and restore them on load. Handle storage being unavailable. Restored messages must not re-trigger actions.

## 6. Writing

- Plain, short and warm. Sentence case. Buttons say what they do: "Place order", not "Submit".
- Say "Non-veg", "Tree nuts" and "On the way", never the raw values.
- Format money as `₹1,250` with Indian digit grouping.
- Genie may answer in English or Hinglish. The interface itself stays in English.

## 7. Quality bar

- Works at 360, 390, 768, 1024 and 1440px with no horizontal scrolling. Touch targets are at least 44px.
- Full keyboard use, visible focus, and focus moved into and back out of sheets and dialogs. Enter sends.
- WCAG AA contrast. Never use colour alone for diet, status or errors.
- Announce new replies and status changes in a polite live region, once each and not per text chunk.
- Auto-scroll only if the user is already near the bottom. Otherwise show "New message".
- Long names such as "Hyderabadi Chicken Biryani (Regular)" and 10-item carts do not break the ticket.

## 8. How to work

1. Reply first with a short plan: file structure, the ticket's states and what triggers each, and anything in this brief that conflicts with the code. Wait for my approval.
2. Build in this order: tokens and layout, ticket (all states), chat and trace, onboarding and account, orders, phone layout.
3. Test in a real browser and look at screenshots at 390px and 1440px for: first visit, empty chat, working, cart, confirm, above ₹2,000, each tracking step, cancelled, and error. Fix what looks wrong before showing me. If there is no LLM key, mock the `/api/chat/stream` events in the test only, never in shipped code.
4. Run `python -m pytest -q` and confirm that `git diff --stat` lists only files in `static/`.

## 9. Done when

- A new user can go from opening the page to a tracked order without seeing a technical term.
- A user can order, change quantity, confirm, track and cancel on a 390px phone.
- Nothing is ordered without an explicit press or a typed yes, and carts above ₹2,000 need the extra approval.
- A veg user with a peanut allergy can see at all times that both rules are being applied.
- Reloading in the middle of an order restores the chat, the cart and live tracking.
- All existing tests pass and no file outside `static/` changed.