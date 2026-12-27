/* Genie by Twiggy — order ticket frontend (no build step) */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = (n) => '₹' + Number(n || 0).toLocaleString('en-IN');

const CITIES = {
  Bengaluru: [12.9716, 77.5946], Mumbai: [19.0760, 72.8777],
  Delhi: [28.6139, 77.2090], Hyderabad: [17.3850, 78.4867],
  Chennai: [13.0827, 80.2707], Pune: [18.5204, 73.8567],
};
const DIETS = [
  { value: 'veg', label: 'Veg', veg: 'veg' },
  { value: 'jain', label: 'Jain', veg: 'veg' },
  { value: 'eggetarian', label: 'Eggetarian', veg: 'egg' },
  { value: 'nonveg', label: 'Non-veg', veg: 'nonveg' },
];
const ALLERGENS = [
  ['dairy', 'Dairy'], ['gluten', 'Gluten'], ['soy', 'Soy'], ['peanut', 'Peanut'],
  ['tree_nut', 'Tree nuts'], ['egg', 'Egg'], ['shellfish', 'Shellfish'],
];
const STEPS = ['Order placed', 'Accepted', 'Preparing', 'On the way', 'Delivered'];
const STATUSES = ['PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED'];
const CANCELLABLE = ['PLACED', 'ACCEPTED', 'PREPARING'];

const ERRORS = {
  dish_not_allowed: 'That dish does not fit your food rules, so Genie left it out.',
  restaurant_closed: 'That restaurant is closed right now.',
  cart_changed: 'Your cart changed since the preview, so this confirmation expired.',
  confirmation_expired: 'That confirmation timed out. Ask Genie to show the cart again.',
  confirmation_already_used: 'That order was already placed.',
  invalid_confirmation: 'Genie needs a fresh order preview before placing.',
  high_value_requires_approval: 'Orders above ₹2,000 need your approval first.',
  too_late_to_cancel: 'The food is already on its way, so it cannot be cancelled.',
  item_not_in_cart: 'That item is no longer in your cart.',
  empty_cart: 'Your cart is empty.',
  confirmation_required: 'Please confirm the order before placing it.',
  unknown_tool: 'Genie could not finish that step.',
};
const REASONS = {
  not_vegetarian: 'not vegetarian',
  not_jain_friendly_or_vegetarian: 'not Jain-friendly',
  not_eggetarian: 'not eggetarian',
  unknown_diet: 'diet not recognised',
};

const state = {
  token: null, user: null, cart: null, orders: [], activeOrder: null,
  ticket: 'empty', cartChangedInTurn: false, pendingPreview: null,
  approveChecked: false, placing: false, cancelPending: false,
  busy: false, queue: [], messages: [], dishInfo: {}, restNames: {},
  orderStream: null, orderPoll: null, lastFocus: null, nearBottom: true,
  showTechnical: false, pendingStartMessage: null, onboardStep: 1,
  onboardDiet: 'veg', onboardAllergens: new Set(), authMode: 'guest',
};

/* Dish metadata cache (public catalogue data, used for food marks & spice meters) */
const DISH_CACHE_KEY = 'twiggy_dish_info';
function loadDishCache() {
  try { state.dishInfo = JSON.parse(localStorage.getItem(DISH_CACHE_KEY) || '{}') || {}; }
  catch { state.dishInfo = {}; }
}
function saveDishCache() {
  try {
    const keys = Object.keys(state.dishInfo);
    const trimmed = keys.length > 600
      ? Object.fromEntries(keys.slice(-600).map(k => [k, state.dishInfo[k]])) : state.dishInfo;
    localStorage.setItem(DISH_CACHE_KEY, JSON.stringify(trimmed));
    state.dishInfo = trimmed;
  } catch { /* storage unavailable */ }
}
async function ensureDishInfo() {
  const rid = state.cart?.restaurant_id;
  if (!rid) return;
  const ids = (state.cart?.items || []).map(i => i.dish_id);
  if (ids.length && ids.every(id => state.dishInfo[id])) return;
  const r = await api(`/restaurants/${encodeURIComponent(rid)}/menu`);
  if (!r.ok || !r.data) return;
  if (r.data.restaurant?.name) state.restNames[rid] = r.data.restaurant.name;
  for (const d of (r.data.menu || [])) state.dishInfo[d.id] = d;
  saveDishCache();
  renderTicket();
}

/* ---------- Helpers ---------- */
function announce(text) {
  const el = $('liveRegion');
  el.textContent = '';
  setTimeout(() => { el.textContent = text; }, 20);
}
function statusLabel(s) {
  return ({ PLACED: 'Order placed', ACCEPTED: 'Accepted', PREPARING: 'Preparing',
    OUT_FOR_DELIVERY: 'On the way', DELIVERED: 'Delivered', CANCELLED: 'Cancelled' })[s] || s;
}
function reasonWords(r) {
  if (!r) return '';
  if (r.startsWith('allergen:')) return 'contains ' + r.slice(9).replace(/,/g, ', ').replace(/_/g, ' ');
  return REASONS[r] || r.replace(/_/g, ' ');
}
function errorSentence(code, reasons) {
  if (code === 'dish_not_allowed' && reasons && reasons.length) {
    return 'Skipped: ' + reasons.map(reasonWords).join('; ') + '.';
  }
  return ERRORS[code] || 'That did not work. Please try again.';
}
function dietLabel(d) {
  return ({ veg: 'Veg', jain: 'Jain', eggetarian: 'Eggetarian', nonveg: 'Non-veg' })[d] || d;
}
function allergenLabel(a) {
  return (ALLERGENS.find(x => x[0] === a) || [a, a])[1];
}
function markSvg(kind) {
  if (kind === 'nonveg') {
    return `<span class="mark" role="img" aria-label="Non-veg"><svg viewBox="0 0 20 20"><rect x="1.5" y="1.5" width="17" height="17" fill="none" stroke="#9A3412" stroke-width="2"/><polygon points="10,5 15,14 5,14" fill="#9A3412"/></svg></span>`;
  }
  if (kind === 'egg') {
    return `<span class="mark" role="img" aria-label="Egg"><svg viewBox="0 0 20 20"><rect x="1.5" y="1.5" width="17" height="17" fill="none" stroke="#B07A00" stroke-width="2"/><circle cx="10" cy="10" r="4" fill="#B07A00"/></svg></span>`;
  }
  if (kind === 'veg') {
    return `<span class="mark" role="img" aria-label="Veg"><svg viewBox="0 0 20 20"><rect x="1.5" y="1.5" width="17" height="17" fill="none" stroke="#0B7A34" stroke-width="2"/><circle cx="10" cy="10" r="4.2" fill="#0B7A34"/></svg></span>`;
  }
  return '<span class="mark" aria-hidden="true"></span>';
}
function spiceMeter(level) {
  const n = Math.max(0, Math.min(5, Number(level) || 0));
  const bars = Array.from({ length: 5 }, (_, i) => `<i class="${i < n ? 'on' : ''}"></i>`).join('');
  return `<span class="spice-meter" role="img" aria-label="Spice ${n} of 5">${bars}</span> <span class="muted">Spice ${n} of 5</span>`;
}
function dishKind(id) { return (state.dishInfo[id] || {}).veg_type || ''; }
function dishName(id) { return (state.dishInfo[id] || {}).name || id; }
function restName(id) { return state.restNames[id] || id; }
function cartEta() {
  const items = state.cart?.items || [];
  return items.length ? Math.max(...items.map(i => Number(i.eta_minutes) || 0)) : 0;
}
function storageKey() { return 'twiggy_chat_' + (state.user?.user_id || 'guest'); }
function loadHistory() {
  try {
    const raw = localStorage.getItem(storageKey());
    const arr = raw ? JSON.parse(raw) : [];
    state.messages = Array.isArray(arr) ? arr.slice(-30).map(m => ({
      role: m.role, text: m.text || '', steps: [], technical: [], working: false, restored: true,
    })) : [];
  } catch { state.messages = []; }
}
function saveHistory() {
  try {
    const small = state.messages.filter(m => !m.working).slice(-30)
      .map(m => ({ role: m.role, text: m.text }));
    localStorage.setItem(storageKey(), JSON.stringify(small));
  } catch { /* storage unavailable */ }
}
async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (state.token) headers.Authorization = 'Bearer ' + state.token;
  if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  const r = await fetch(path, { ...opts, headers });
  if (r.status === 401) {
    logout('Your session has expired. Please sign in again.');
    throw new Error('Unauthorized');
  }
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  return { ok: r.ok, status: r.status, data };
}

/* ---------- Focus & sheets ---------- */
function openSheet(name) {
  state.lastFocus = document.activeElement;
  $(name + 'Overlay').hidden = false;
  $(name + 'Sheet').hidden = false;
  const focusable = $(name + 'Sheet').querySelector('button, input, select, [tabindex]:not([tabindex="-1"])');
  if (focusable) focusable.focus();
}
function closeSheet(name) {
  $(name + 'Overlay').hidden = true;
  $(name + 'Sheet').hidden = true;
  if (state.lastFocus && state.lastFocus.focus) state.lastFocus.focus();
}
function closeAllSheets() {
  ['orders', 'account', 'ticket'].forEach(n => {
    $(n + 'Overlay').hidden = true;
    $(n + 'Sheet').hidden = true;
  });
  if (state.lastFocus && state.lastFocus.focus) state.lastFocus.focus();
}

/* ---------- Onboarding ---------- */
function renderDietChoices() {
  $('dietGrid').innerHTML = DIETS.map(d =>
    `<button type="button" class="diet-choice" data-diet="${d.value}" aria-pressed="${state.onboardDiet === d.value}">
      ${markSvg(d.veg)}<span>${d.label}</span></button>`).join('');
}
function renderAllergenChips() {
  $('allergenChips').innerHTML = ALLERGENS.map(([v, label]) =>
    `<button type="button" class="chip" data-allergen="${v}" aria-pressed="${state.onboardAllergens.has(v)}">${label}</button>`).join('');
}
function renderOnboardStep() {
  renderDietChoices();
  renderAllergenChips();
  $('stepIndicator').textContent = state.onboardStep === 1
    ? 'Step 1 of 2 · Your food rules' : 'Step 2 of 2 · How to sign in';
  $('accountFields').hidden = state.onboardStep !== 2;
  $('onboardActions').innerHTML = state.onboardStep === 1
    ? `<button type="button" class="primary-btn" id="toStep2">Continue →</button>
       <button type="button" class="text-btn" id="skipToGuest">Continue as guest</button>`
    : `<button type="submit" class="primary-btn" id="createAccountBtn">Create account</button>
       <button type="button" class="text-btn" id="guestBtn">Try without an account</button>
       <button type="button" class="text-btn" id="loginLink">Log in</button>`;
}
function onboardPayload() {
  const city = $('onboardCity').value;
  const [lat, lng] = CITIES[city];
  return {
    diet: state.onboardDiet,
    allergens: [...state.onboardAllergens],
    city, address: $('onboardAddress').value.trim(),
    budget: Number($('onboardBudget').value || 500),
    lat, lng,
  };
}
function showOnboardError(msg) {
  $('onboardError').hidden = false;
  $('onboardError').textContent = msg;
}
async function finishOnboarding(result) {
  state.token = result.token;
  try { localStorage.setItem('twiggy_token', result.token); } catch { /* ignore */ }
  state.user = (await api('/api/me')).data;
  state.cart = (await api('/api/cart')).data;
  state.restNames = {};
  loadHistory();
  await refreshOrders();
  showApp();
  await ensureDishInfo();
  if (state.pendingStartMessage) {
    const msg = state.pendingStartMessage;
    state.pendingStartMessage = null;
    sendMessage(msg);
  }
}
async function authRequest(kind) {
  $('onboardError').hidden = true;
  const base = onboardPayload();
  let path, body;
  if (kind === 'guest') {
    path = '/api/eval/token'; body = base;
  } else if (kind === 'signup') {
    path = '/api/auth/signup';
    body = { ...base, email: $('onboardEmail').value.trim(), password: $('onboardPassword').value };
    if (!body.email || body.password.length < 6) {
      return showOnboardError('Enter an email and a password of at least 6 characters.');
    }
  } else {
    path = '/api/auth/login';
    body = { email: $('onboardEmail').value.trim(), password: $('onboardPassword').value };
  }
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) {
    if (r.status === 409) return showOnboardError('That email is already registered. Try logging in.');
    if (r.status === 401) return showOnboardError('Email or password was not recognised.');
    return showOnboardError(d.detail ? (typeof d.detail === 'string' ? d.detail : 'Could not sign in.') : 'Could not sign in.');
  }
  await finishOnboarding(d);
}

/* ---------- Account & orders sheets ---------- */
async function refreshOrders() {
  const r = await api('/api/orders');
  if (r.ok) state.orders = r.data.orders || [];
}
function renderAccount() {
  const u = state.user || {};
  const allergens = u.allergens || [];
  const tokenMasked = state.token ? state.token.slice(0, 6) + '••••••••' + state.token.slice(-4) : '';
  const cfg = JSON.stringify({ mcpServers: { twiggy: {
    url: location.origin + '/mcp',
    headers: { Authorization: 'Bearer ' + (state.token || '') },
  } } }, null, 2);
  $('accountBody').innerHTML = `
    <form id="accountForm">
      <label class="field">Diet
        <select id="accDiet">${DIETS.map(d => `<option value="${d.value}" ${u.diet === d.value ? 'selected' : ''}>${d.label}</option>`).join('')}</select>
      </label>
      <fieldset style="border:0;padding:0;margin:0 0 16px"><legend class="field" style="margin:0">Allergens</legend>
        <div class="allergen-chips">${ALLERGENS.map(([v, l]) =>
          `<button type="button" class="chip acc-chip" data-allergen="${v}" aria-pressed="${allergens.includes(v)}">${l}</button>`).join('')}</div>
      </fieldset>
      <label class="field">City
        <select id="accCity">${Object.keys(CITIES).map(c => `<option ${u.city === c ? 'selected' : ''}>${c}</option>`).join('')}</select>
      </label>
      <label class="field">Delivery address
        <input id="accAddress" value="${esc(u.address || '')}" placeholder="Flat, street, landmark" />
      </label>
      <label class="field">Default budget (₹)
        <input id="accBudget" type="number" min="0" step="50" value="${u.budget || 500}" />
      </label>
      <div class="inline-error" id="accError" role="alert" hidden></div>
      <button type="submit" class="primary-btn" style="width:100%">Save changes</button>
    </form>
    <hr class="hairline" />
    <h3>Connect another assistant</h3>
    <p class="muted">Use this address and token in Claude, Cursor or MCP Inspector.</p>
    <div class="mcp-box"><strong>${esc(location.origin + '/mcp')}</strong>
      <div>${esc(tokenMasked)}</div>
      <div class="actions">
        <button type="button" class="secondary-btn" id="showTokenBtn">Show token</button>
        <button type="button" class="secondary-btn" id="copyTokenBtn">Copy token</button>
        <button type="button" class="secondary-btn" id="copyCfgBtn">Copy config</button>
      </div>
      <pre id="mcpCfg" hidden>${esc(cfg)}</pre>
    </div>
    <p class="muted">Logging in again replaces this token and disconnects other assistants.</p>
    <hr class="hairline" />
    <button type="button" class="secondary-btn" id="logoutBtn" style="width:100%">Log out</button>
    ${u.email ? '' : '<p class="muted">You are ordering as a guest. After logging out you cannot get this account back.</p>'}`;
}
function renderOrders() {
  if (!state.orders.length) {
    $('ordersBody').innerHTML = '<p class="muted">No orders yet.</p>';
    return;
  }
  $('ordersBody').innerHTML = state.orders.map(o => {
    const tag = o.status === 'DELIVERED' ? 'done' : (o.status === 'CANCELLED' ? 'bad' : '');
    const date = o.created_at ? new Date(o.created_at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' }) : '';
    const items = (o.items || []).map(i => `${esc(i.name)} × ${i.qty}`).join(', ');
    return `<div class="order-card">
      <div class="order-card-head"><span>${esc(o.restaurant_name || restName(o.restaurant_id))} · ${money(o.total)}</span>
        <span class="status-tag ${tag}">${statusLabel(o.status)}</span></div>
      <p class="muted">${items}</p>
      <p class="muted">${date} · Order #${o.order_id}</p>
      <button type="button" class="secondary-btn" data-reorder="${o.order_id}">Order again</button>
    </div>`;
  }).join('');
}
async function logout(notice) {
  stopTracking();
  state.token = null; state.user = null; state.cart = null; state.orders = [];
  state.activeOrder = null; state.messages = []; state.ticket = 'empty';
  try { localStorage.removeItem('twiggy_token'); } catch { /* ignore */ }
  closeAllSheets();
  $('app').hidden = true; $('headerNav').hidden = true; $('onboarding').hidden = false;
  state.onboardStep = 1; state.authMode = 'guest';
  renderOnboardStep();
  if (notice) showOnboardError(notice);
}

/* ---------- Ticket ---------- */
function ticketItemsHTML(interactive) {
  const items = state.cart?.items || [];
  if (!items.length) return '';
  return items.map(i => {
    const info = state.dishInfo[i.dish_id] || {};
    const meta = [markSvg(dishKind(i.dish_id)),
      info.spice_level != null ? spiceMeter(info.spice_level) : ''].join(' ');
    const warn = i.safe === false
      ? `<div class="warn-note">Not added safely: ${esc((i.unsafe_reasons || []).map(reasonWords).join('; '))}. Remove it before ordering.</div>` : '';
    const right = interactive
      ? `<div class="ticket-item-right"><div class="ticket-item-price num">${money(i.line_total)}</div>
           <div class="qty-stepper">
             <button type="button" data-act="qty" data-dish="${esc(i.dish_id)}" data-delta="-1" aria-label="Decrease quantity of ${esc(i.name)}">−</button>
             <span class="num">${i.qty}</span>
             <button type="button" data-act="qty" data-dish="${esc(i.dish_id)}" data-delta="1" aria-label="Increase quantity of ${esc(i.name)}">+</button>
           </div>
           <button type="button" class="remove-btn" data-act="remove" data-dish="${esc(i.dish_id)}">Remove</button></div>`
      : `<div class="ticket-item-right ticket-item-price num">${money(i.line_total)}</div><div class="muted">× ${i.qty}</div>`;
    return `<div class="ticket-item">${markSvg(dishKind(i.dish_id))}
      <div><div class="ticket-item-name">${esc(i.name)}</div>
        <div class="ticket-item-meta">${info.spice_level != null ? spiceMeter(info.spice_level) : ''}</div>${warn}</div>
      ${right}</div>`;
  }).join('');
}

function ticketHTML() {
  const u = state.user || {};
  const rulesLine = [dietLabel(u.diet), ...(u.allergens || []).map(a => 'No ' + allergenLabel(a).toLowerCase())].join(' · ');
  const address = u.address || u.city || '';
  const total = state.cart?.total || 0;
  const eta = cartEta();

  if (state.ticket === 'tracker' || state.ticket === 'cancelled') {
    const o = state.activeOrder;
    if (!o) return '<h2>Order ticket</h2><p class="muted">No active order.</p>';
    const cancelled = o.status === 'CANCELLED';
    const stepIdx = STATUSES.indexOf(o.status);
    const steps = cancelled
      ? `<p class="warn-note">Order cancelled. Nothing is being prepared.</p>`
      : `<ol class="steps">${STEPS.map((label, i) => {
          const done = i < stepIdx || o.status === 'DELIVERED';
          const current = i === stepIdx && o.status !== 'DELIVERED';
          return `<li class="${done ? 'done' : current ? 'current' : ''}">
            <span class="step-dot">${done ? '✓' : ''}</span><span>${label}</span></li>`;
        }).join('')}</ol>`;
    const canCancel = CANCELLABLE.includes(o.status);
    const cancelUI = canCancel
      ? (state.cancelPending
          ? `<div class="cancel-confirm"><span>Cancel this order?</span>
               <button type="button" class="secondary-btn" data-act="cancel-yes">Yes, cancel</button>
               <button type="button" class="text-btn" data-act="cancel-no">Keep order</button></div>`
          : `<button type="button" class="text-btn" data-act="cancel-ask">Cancel order</button>`)
      : '';
    return `<h2>${cancelled ? 'Order cancelled' : statusLabel(o.status)}</h2>
      <p class="ticket-sub">${esc(o.restaurant_name || restName(o.restaurant_id))} · ${esc(address)}</p>
      ${steps}
      <p class="ticket-eta">${cancelled ? '' : (o.status === 'DELIVERED' ? 'Delivered' : 'About ' + (o.eta_minutes || eta) + ' min')}</p>
      <hr class="hairline" />
      ${(o.items || []).map(i => `<div class="ticket-item">${markSvg(dishKind(i.dish_id))}
        <div class="ticket-item-name">${esc(i.name)}</div>
        <div class="ticket-item-right num">${money(i.line_total)}<div class="muted">× ${i.qty}</div></div></div>`).join('')}
      <hr class="hairline" />
      <div class="ticket-total-row"><span class="ticket-total num">${money(o.total)}</span>
        <span class="muted">Order #${o.order_id}</span></div>
      ${cancelUI}<div id="ticketInlineError" class="inline-error" hidden></div>`;
  }

  if (state.ticket === 'confirm' || state.ticket === 'high-value' || state.ticket === 'placing') {
    const high = state.ticket === 'high-value' || state.pendingPreview?.needs_approval;
    const disabled = state.placing || (high && !state.approveChecked)
      || state.cart?.restaurant_is_open === false
      || (state.cart?.items || []).some(i => i.safe === false);
    const btnText = state.placing ? 'Placing your order…'
      : high ? `Approve and place order, ${money(total)}` : `Place order, ${money(total)}`;
    return `<h2>${state.placing ? 'Placing your order' : 'Ready to order?'}</h2>
      <p class="ticket-sub">${esc(state.cart?.restaurant_name || restName(state.cart?.restaurant_id))} · ${esc(address)}</p>
      ${ticketItemsHTML(false)}
      <hr class="hairline" />
      <div class="ticket-total-row"><span class="ticket-total num">${money(total)}</span>
        <span class="ticket-eta">${eta ? 'About ' + eta + ' min' : ''}</span></div>
      <p class="safety-note">${esc(rulesLine)} · rules applied</p>
      ${high ? `<div class="big-amount num">${money(total)}</div>
        <label class="approval-check"><input type="checkbox" id="approveBox" ${state.approveChecked ? 'checked' : ''} />
          I approve ${money(total)} for this order</label>` : ''}
      <button type="button" class="primary-btn" data-act="${high ? 'approve' : 'place'}" ${disabled ? 'disabled' : ''}>${btnText}</button>
      <button type="button" class="text-btn" data-act="keep-editing" ${state.placing ? 'disabled' : ''}>Keep editing</button>
      <div id="ticketInlineError" class="inline-error" hidden></div>`;
  }

  const items = state.cart?.items || [];
  if (!items.length) {
    return `<h2>Order ticket</h2>
      <p class="ticket-sub">Nothing here yet</p>
      <p class="muted">Tell Genie what you feel like and your order will appear here.</p>`;
  }
  const over = state.cart?.over_budget ? `₹${(total - (u.budget || 0)).toLocaleString('en-IN')} over your ${money(u.budget)} budget` : '';
  const unsafe = items.some(i => i.safe === false);
  const closed = state.cart?.restaurant_is_open === false;
  return `<h2>${esc(state.cart.restaurant_name || restName(state.cart.restaurant_id))}</h2>
    <p class="ticket-sub">${esc(address)}</p>
    ${ticketItemsHTML(true)}
    <hr class="hairline" />
    <div class="ticket-total-row"><span class="ticket-total num">${money(total)}</span>
      <span class="ticket-eta">${eta ? 'About ' + eta + ' min' : ''}</span></div>
    ${over ? `<p class="budget-note over">${over}</p>` : `<p class="budget-note">Budget ${money(u.budget)} · ${esc(rulesLine)}</p>`}
    ${closed ? '<p class="warn-note">This restaurant is closed right now.</p>' : ''}
    ${unsafe ? '<p class="warn-note">Remove flagged items before ordering.</p>' : ''}
    <div class="clear-row"><button type="button" class="remove-btn" data-act="clear">Clear ticket</button></div>`;
}

function renderTicket() {
  const html = ticketHTML();
  $('ticketBody').innerHTML = html;
  $('ticketSheetBody').innerHTML = html;
  // Active order strip when a new cart exists during an unfinished order
  const active = state.activeOrder;
  const hasActive = active && !['DELIVERED', 'CANCELLED'].includes(active.status);
  const hasCart = (state.cart?.items || []).length > 0;
  $('activeOrderStrip').hidden = !(hasActive && hasCart && state.ticket !== 'tracker');
  if (hasActive && hasCart && state.ticket !== 'tracker') {
    $('activeOrderStrip').innerHTML = `<span>Order #${active.order_id} · ${statusLabel(active.status)}</span>
      <button type="button" data-act="view-active">View order</button>`;
  }
  // Mobile bar above input
  const bar = $('mobileTicketBar');
  let barText = '';
  if (hasActive && !hasCart) barText = `Order #${active.order_id} · ${statusLabel(active.status)}`;
  else if (hasCart) barText = `${state.cart.item_count} item${state.cart.item_count === 1 ? '' : 's'}, ${money(state.cart.total)}`;
  bar.hidden = !barText;
  bar.textContent = barText ? barText + '  ·  View ticket' : '';
}

async function cartAction(act, dish, delta) {
  let prev = state.cart;
  if (act === 'qty') {
    const item = (state.cart?.items || []).find(i => i.dish_id === dish);
    if (!item) return;
    const next = Math.max(0, item.qty + Number(delta));
    state.cart = { ...state.cart, items: state.cart.items.map(i => i.dish_id === dish ? { ...i, qty: next } : i) };
    state.cart.items = state.cart.items.filter(i => i.qty > 0);
    renderTicket();
    const r = await api(`/api/cart/items/${encodeURIComponent(dish)}`, { method: 'PATCH', body: JSON.stringify({ qty: next }) });
    if (!r.ok) { state.cart = prev; renderTicket(); ticketError(errorSentence(r.data?.detail?.error)); return; }
    const fresh = await api('/api/cart');
    state.cart = fresh.ok ? fresh.data : r.data; renderTicket();
  } else if (act === 'remove') {
    state.cart = { ...state.cart, items: state.cart.items.filter(i => i.dish_id !== dish) };
    renderTicket();
    const r = await api(`/api/cart/items/${encodeURIComponent(dish)}`, { method: 'DELETE' });
    if (!r.ok) { state.cart = prev; renderTicket(); ticketError(errorSentence(r.data?.detail?.error)); return; }
    const fresh = await api('/api/cart');
    state.cart = fresh.ok ? fresh.data : r.data;
    if (state.ticket === 'confirm' || state.ticket === 'high-value') state.ticket = 'cart';
    renderTicket();
  } else if (act === 'clear') {
    const r = await api('/api/cart', { method: 'DELETE' });
    if (!r.ok) return ticketError('Could not clear your ticket.');
    const fresh = await api('/api/cart');
    state.cart = fresh.ok ? fresh.data : { items: [], total: 0, item_count: 0 };
    state.ticket = 'empty'; renderTicket();
  }
  await ensureDishInfo();
}
function ticketError(msg) {
  const el = $('ticketBody').querySelector('#ticketInlineError') || $('ticketSheetBody').querySelector('#ticketInlineError');
  if (!el) return;
  el.textContent = msg; el.hidden = false;
}

/* ---------- Chat & trace ---------- */
function plainStep(ev) {
  const { name, args = {}, result = {} } = ev;
  if (name === 'search_restaurants') {
    const n = result.count ?? (result.restaurants || []).length;
    return { text: `Checked ${n} restaurant${n === 1 ? '' : 's'}`, count: n };
  }
  if (name === 'get_menu') {
    const rn = result.restaurant?.name || restName(args.restaurant_id);
    if (result.restaurant?.name) state.restNames[args.restaurant_id] = result.restaurant.name;
    for (const d of (result.menu || [])) state.dishInfo[d.id] = d;
    saveDishCache();
    return `Looked at ${rn}'s menu`;
  }
  if (name === 'add_to_cart') {
    const dn = dishName(args.dish_id);
    if (result.error) {
      const why = (result.reasons || []).map(reasonWords).join('; ') || errorSentence(result.error);
      return `Skipped ${dn}: ${why}`;
    }
    if (result.added) state.dishInfo[args.dish_id] = { ...(state.dishInfo[args.dish_id] || {}), name: dn };
    return `Added ${dn} × ${args.qty || 1}`;
  }
  if (name === 'place_order') return result.ok ? 'Placed your order' : errorSentence(result.error);
  if (name === 'track_order' || name === 'cancel_order') {
    if (result.order) { state.activeOrder = result.order; renderTicket(); }
    return name === 'cancel_order' ? 'Cancelled your order' : 'Checked your order';
  }
  if (name === 'view_cart' || name === 'preview_order') return null;
  if (result.error) return errorSentence(result.error, result.reasons);
  return name.replace(/_/g, ' ');
}
function renderMessages() {
  const box = $('messages');
  const greeting = $('greeting');
  box.innerHTML = '';
  if (greeting) box.appendChild(greeting);
  const html = state.messages.map((m, idx) => {
    if (m.role === 'user') return `<div class="msg-user">${esc(m.text)}</div>`;
    const steps = (m.steps || []).filter(Boolean);
    const summary = steps.length
      ? `<details class="trace-summary"><summary>${esc(m.traceSummary || `${steps.length} steps`)}</summary>
          <ul class="trace-list">${steps.map(s =>
            `<li class="${s.blocked ? 'blocked' : 'added'}">${esc(s.text)}</li>`).join('')}</ul>
          <details class="tech-details"><summary>Technical details</summary>
            <pre>${esc((m.technical || []).map(t => JSON.stringify(t)).join('\n'))}</pre></details>
        </details>` : (m.technical?.length ? `<details class="tech-details"><summary>Technical details</summary>
          <pre>${esc(m.technical.map(t => JSON.stringify(t)).join('\n'))}</pre></details>` : '');
    const working = m.working
      ? `<div class="working-state"><span class="working-dot"></span><span>${esc(m.workingText || 'Looking for options')}</span></div>`
      : '';
    const retry = m.error
      ? `<div class="retry-row"><button type="button" class="secondary-btn" data-retry="${idx}">Try again</button></div>` : '';
    const text = m.text
      ? `<div class="msg-genie">${m.text.split('\n').map(p => `<p>${inlineMd(esc(p))}</p>`).join('')}${steps.length && !m.working ? summary : ''}${retry}</div>`
      : `<div class="msg-genie">${working}${steps.length ? `<ul class="trace-list">${steps.map(s =>
          `<li class="${s.blocked ? 'blocked' : 'added'}">${esc(s.text)}</li>`).join('')}</ul>` : ''}</div>`;
    return text;
  }).join('');
  box.insertAdjacentHTML('beforeend', html);
  if (state.nearBottom) box.scrollTop = box.scrollHeight;
}
function inlineMd(s) {
  return s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>');
}
function troopSummary(steps) {
  const restaurants = steps.filter(s => s.name === 'search_restaurants')
    .reduce((a, s) => a + (s.count || 0), 0);
  const menus = steps.filter(s => s.name === 'get_menu').length;
  const bits = [];
  if (restaurants) bits.push(`Checked ${restaurants} restaurant${restaurants === 1 ? '' : 's'}`);
  if (menus) bits.push(`${menus} menu${menus === 1 ? '' : 's'}`);
  return bits.length ? bits.join(' and ') : `${steps.length} step${steps.length === 1 ? '' : 's'}`;
}
function sendMessage(text) {
  const msg = (text || '').trim();
  if (!msg) return;
  state.messages.push({ role: 'user', text: msg });
  const genie = { role: 'genie', text: '', steps: [], technical: [], working: true,
    workingText: 'Looking for options', error: false };
  state.messages.push(genie);
  renderMessages();
  state.queue.push({ text: msg, genie });
  if (!state.busy) drainQueue();
}
async function drainQueue() {
  if (state.busy || !state.queue.length) return;
  state.busy = true;
  const { text, genie } = state.queue.shift();
  try {
    await runTurn(text, genie);
  } finally {
    state.busy = false;
    if (state.queue.length) drainQueue();
  }
}
function readSSE(response, onEvent) {
  return (async () => {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() || '';
      for (const block of blocks) {
        const line = block.split('\n').find(l => l.startsWith('data: '));
        if (!line) continue;
        try { onEvent(JSON.parse(line.slice(6))); } catch { /* ignore */ }
      }
    }
  })();
}
async function runTurn(text, genie) {
  state.cartChangedInTurn = false;
  state.pendingPreview = null;
  state.approveChecked = false;
  const isPlace = /^(yes|yeah|yep|confirm|place it|place the order|yes, approve)/i.test(text);
  if (isPlace) { state.placing = true; renderTicket(); }

  const r = await fetch('/api/chat/stream', {
    method: 'POST',
    headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: text }),
  });
  if (r.status === 401) { logout('Your session has expired. Please sign in again.'); return; }
  if (!r.ok) {
    genie.working = false; genie.error = true;
    genie.text = 'Genie could not finish that. Your cart is unchanged since the last update.';
    renderMessages(); return;
  }
  let usage = null;
  await readSSE(r, (ev) => {
    const d = ev.data || {};
    if (ev.type === 'tool_result') {
      const label = plainStep(d);
      const step = typeof label === 'object' && label ? label : { text: label };
      genie.steps.push({ name: d.name, text: step.text || 'Completed a step',
        count: step.count, blocked: !!d.blocked });
      genie.technical.push(d);
      genie.workingText = step.text || 'Checking options';
      renderMessages();
    } else if (ev.type === 'cart') {
      state.cart = d; state.cartChangedInTurn = true;
      if (state.ticket !== 'placing') state.ticket = 'cart';
      renderTicket();
      ensureDishInfo();
    } else if (ev.type === 'preview') {
      state.pendingPreview = d;
    } else if (ev.type === 'delta') {
      genie.text += d.text || '';
      renderMessages();
    } else if (ev.type === 'order_status') {
      state.activeOrder = d; state.ticket = d.status === 'CANCELLED' ? 'cancelled' : 'tracker';
      renderTicket();
    } else if (ev.type === 'error') {
      genie.technical.push({ error: d.message });
      genie.error = true;
      genie.text = 'Genie could not finish that. Your cart is unchanged since the last update.';
      genie.working = false;
      renderMessages();
    } else if (ev.type === 'done') {
      usage = d;
    }
  });
  genie.working = false;
  genie.traceSummary = troopSummary(genie.steps.filter(s => s.name));
  if (usage) genie.technical.push({ done: usage });
  if (!genie.text && !genie.error) genie.text = 'Let me know what you would like to change.';
  renderMessages();
  announce('Genie replied');
  saveHistory();

  const total = state.cart?.total || 0;
  const high = total > 2000 || !!state.pendingPreview?.needs_approval;
  state.placing = false;
  if (usage?.order_id) {
    await refreshOrders();
    await startTracking(usage.order_id);
    state.ticket = 'tracker';
    renderTicket();
  } else if (isPlace) {
    state.ticket = total > 0 ? (high ? 'high-value' : 'confirm') : 'empty';
    ticketError('Your order was not placed. Review the ticket and try again.');
  } else if (state.cartChangedInTurn && (state.cart?.items || []).length) {
    state.ticket = high ? 'high-value' : 'confirm';
  } else if (state.cart?.items?.length) {
    state.ticket = 'cart';
  }
  renderTicket();
}

/* ---------- Live tracking ---------- */
function stopTracking() {
  if (state.orderStream) { try { state.orderStream.abort(); } catch { /* ignore */ } state.orderStream = null; }
  if (state.orderPoll) { clearInterval(state.orderPoll); state.orderPoll = null; }
}
async function applyOrderStatus(o) {
  if (!o || o.order_id == null) return;
  const old = state.activeOrder?.status;
  state.activeOrder = o;
  state.ticket = o.status === 'CANCELLED' ? 'cancelled' : 'tracker';
  renderTicket();
  if (old !== o.status) announce('Order ' + statusLabel(o.status));
  if (['DELIVERED', 'CANCELLED'].includes(o.status)) stopTracking();
}
function startPolling(orderId) {
  if (state.orderPoll) clearInterval(state.orderPoll);
  state.orderPoll = setInterval(async () => {
    const r = await api(`/api/orders/${orderId}`);
    if (!r.ok) return stopTracking();
    await applyOrderStatus(r.data);
  }, 5000);
}
async function startTracking(orderId) {
  stopTracking();
  const first = await api(`/api/orders/${orderId}`);
  if (!first.ok) return;
  await applyOrderStatus(first.data);
  if (['DELIVERED', 'CANCELLED', 'OUT_FOR_DELIVERY'].includes(first.data.status)) {
    if (!['DELIVERED', 'CANCELLED'].includes(first.data.status)) startPolling(orderId);
    return;
  }
  state.orderStream = new AbortController();
  try {
    const r = await fetch(`/api/orders/${orderId}/stream`, {
      headers: { Authorization: 'Bearer ' + state.token }, signal: state.orderStream.signal,
    });
    if (r.ok && r.body) {
      await readSSE(r, (ev) => { if (ev.type === 'order_status') applyOrderStatus(ev.data); });
    }
  } catch { /* stream closed */ }
  if (state.activeOrder && !['DELIVERED', 'CANCELLED'].includes(state.activeOrder.status)) {
    startPolling(orderId);
  }
}

/* ---------- Show app / init ---------- */
function renderRules() {
  const u = state.user || {};
  const bits = [dietLabel(u.diet), ...(u.allergens || []).map(a => 'No ' + allergenLabel(a)),
    'Budget ' + money(u.budget)];
  $('rulesText').textContent = bits.join(' · ');
  $('deliverTo').textContent = 'Deliver to ' + (u.city || '');
}
function renderGreeting() {
  const u = state.user || {};
  const examples = u.diet === 'nonveg'
    ? ['Chicken biryani for two', 'Something spicy under ₹400', 'A quick dinner under 30 minutes']
    : u.diet === 'jain'
      ? ['A light Jain lunch', 'Something warm without onion and garlic', 'A Jain dinner under ₹350']
      : ['Something spicy under ₹300', 'A light dinner without dairy', 'A quick lunch under 30 minutes'];
  const latest = state.orders.find(o => o.status === 'DELIVERED') || state.orders[0];
  const usual = latest
    ? `<div class="usual-suggestion">Your usual from ${esc(latest.restaurant_name || restName(latest.restaurant_id))}?
         <button type="button" id="usualBtn">Order it again</button></div>` : '';
  $('greeting').innerHTML = `<div class="season-note">Winter &amp; New Year · warm meals, delivered</div>
    <h1>Namaste, I'm Genie</h1>
    <p>Tell me what you feel like. I'll check your food rules before anything reaches the ticket.</p>
    <div class="onboard-examples">${examples.map(e =>
      `<button type="button" data-example="${esc(e)}">${esc(e)}</button>`).join('')}</div>${usual}`;
}
function showApp() {
  $('onboarding').hidden = true;
  $('app').hidden = false;
  $('headerNav').hidden = false;
  renderRules(); renderGreeting(); renderTicket(); renderMessages();
}

/* ---------- Event wiring ---------- */
function createSnow() {
  const layer = $('snowLayer');
  if (!layer) return;
  const parts = [];
  for (let i = 0; i < 26; i++) {
    const left = (i * 37 + 11) % 100;
    const size = 4 + (i % 4) * 2;
    const fall = 14 + (i % 7) * 2.2;
    const delay = -((i * 1.7) % fall);
    const drift = (i % 2 ? 1 : -1) * (12 + (i % 5) * 8);
    parts.push(`<span class="snow-flake" style="left:${left}%;width:${size}px;height:${size}px;--fall:${fall}s;--delay:${delay}s;--drift:${drift}px"></span>`);
  }
  layer.innerHTML = parts.join('');
}
createSnow();
loadDishCache();
$('onboardCity').innerHTML = Object.keys(CITIES).map(c => `<option>${c}</option>`).join('');
renderOnboardStep();

$('dietGrid').onclick = (e) => {
  const b = e.target.closest('[data-diet]'); if (!b) return;
  state.onboardDiet = b.dataset.diet; renderDietChoices();
};
$('allergenChips').onclick = (e) => {
  const b = e.target.closest('[data-allergen]'); if (!b) return;
  const v = b.dataset.allergen;
  state.onboardAllergens.has(v) ? state.onboardAllergens.delete(v) : state.onboardAllergens.add(v);
  renderAllergenChips();
};
$('onboardForm').addEventListener('click', (e) => {
  if (e.target.id === 'toStep2') { state.onboardStep = 2; state.authMode = 'guest'; renderOnboardStep(); }
  if (e.target.id === 'skipToGuest') { state.authMode = 'guest'; authRequest('guest'); }
  if (e.target.id === 'guestBtn') { state.authMode = 'guest'; authRequest('guest'); }
  if (e.target.id === 'loginLink') { state.authMode = 'login'; renderOnboardStep();
    $('onboardEmail').focus(); $('onboardError').hidden = true;
    $('createAccountBtn').textContent = 'Log in'; }
});
$('onboardForm').onsubmit = (e) => {
  e.preventDefault();
  authRequest(state.authMode === 'login' ? 'login' : (state.onboardStep === 2 ? 'signup' : 'guest'));
};
$('onboardExamples').onclick = (e) => {
  const b = e.target.closest('[data-msg]');
  if (b) { state.pendingStartMessage = b.dataset.msg; state.onboardStep = 1; renderOnboardStep(); $('onboardCard').scrollIntoView({ behavior: 'smooth' }); }
};

$('composer').onsubmit = (e) => {
  e.preventDefault();
  if (!state.token) { state.pendingStartMessage = $('input').value; $('onboardCard').scrollIntoView({ behavior: 'smooth' }); return; }
  const v = $('input').value; $('input').value = '';
  sendMessage(v);
};
$('messages').addEventListener('click', (e) => {
  const ex = e.target.closest('[data-example]');
  if (ex) return sendMessage(ex.dataset.example);
  if (e.target.id === 'usualBtn') {
    const o = state.orders.find(x => x.status === 'DELIVERED') || state.orders[0];
    if (o) sendMessage(`Order again: the same items from ${o.restaurant_name || restName(o.restaurant_id)}`);
  }
  const rt = e.target.closest('[data-retry]');
  if (rt) {
    const idx = Number(rt.dataset.retry);
    const userMsg = [...state.messages.slice(0, idx)].reverse().find(m => m.role === 'user');
    state.messages.splice(idx, 1);
    renderMessages();
    if (userMsg) sendMessage(userMsg.text);
  }
});
$('messages').addEventListener('scroll', () => {
  const el = $('messages');
  state.nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  if (state.nearBottom) $('newMessageBtn').hidden = true;
});
$('newMessageBtn').onclick = () => {
  state.nearBottom = true; $('newMessageBtn').hidden = true;
  $('messages').scrollTop = $('messages').scrollHeight;
};

function onTicketClick(e) {
  const b = e.target.closest('[data-act]'); if (!b) return;
  const act = b.dataset.act;
  if (act === 'qty' || act === 'remove' || act === 'clear') return cartAction(act, b.dataset.dish, b.dataset.delta);
  if (act === 'keep-editing') { state.ticket = 'cart'; renderTicket(); }
  if (act === 'place') { state.placing = true; renderTicket(); sendMessage('yes, place the order'); }
  if (act === 'approve') {
    state.approveChecked = !!$('approveBox')?.checked;
    if (!state.approveChecked) return;
    state.placing = true; renderTicket();
    sendMessage(`yes, approve ${money(state.cart.total)}`);
  }
  if (act === 'cancel-ask') { state.cancelPending = true; renderTicket(); }
  if (act === 'cancel-no') { state.cancelPending = false; renderTicket(); }
  if (act === 'cancel-yes' && state.activeOrder) {
    api(`/api/orders/${state.activeOrder.order_id}/cancel`, { method: 'POST' }).then(async r => {
      if (!r.ok) return ticketError(errorSentence(r.data?.detail?.error));
      state.cancelPending = false;
      await applyOrderStatus(r.data);
      await refreshOrders();
    });
  }
  if (act === 'view-active') { state.ticket = state.activeOrder?.status === 'CANCELLED' ? 'cancelled' : 'tracker'; renderTicket(); }
}
['ticketBody', 'ticketSheetBody', 'activeOrderStrip'].forEach(id => $(id).addEventListener('click', onTicketClick));
$('ticketBody').addEventListener('change', (e) => {
  if (e.target.id === 'approveBox') { state.approveChecked = e.target.checked; renderTicket(); }
});
$('ticketSheetBody').addEventListener('change', (e) => {
  if (e.target.id === 'approveBox') { state.approveChecked = e.target.checked; renderTicket(); }
});

$('editRulesBtn').onclick = () => { renderAccount(); openSheet('account'); };
$('ordersBtn').onclick = async () => { await refreshOrders(); renderOrders(); openSheet('orders'); };
$('accountBtn').onclick = () => { renderAccount(); openSheet('account'); };
$('mobileTicketBar').onclick = () => { renderTicket(); openSheet('ticket'); };
$('closeTicketSheet').onclick = () => closeSheet('ticket');
$('ticketOverlay').onclick = () => closeSheet('ticket');
$('ordersOverlay').onclick = () => closeSheet('orders');
$('accountOverlay').onclick = () => closeSheet('account');
document.querySelectorAll('[data-close]').forEach(b => b.onclick = () => closeSheet(b.dataset.close));
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeAllSheets();
});

$('ordersBody').addEventListener('click', (e) => {
  const b = e.target.closest('[data-reorder]'); if (!b) return;
  const o = state.orders.find(x => x.order_id === Number(b.dataset.reorder));
  if (!o) return;
  closeSheet('orders');
  sendMessage(`Order again: ${(o.items || []).map(i => i.name).join(', ')} from ${o.restaurant_name || restName(o.restaurant_id)}`);
});

$('accountBody').addEventListener('click', (e) => {
  const chip = e.target.closest('.acc-chip');
  if (chip) {
    const v = chip.dataset.allergen;
    const set = new Set(state.user.allergens || []);
    set.has(v) ? set.delete(v) : set.add(v);
    state.user.allergens = [...set];
    chip.setAttribute('aria-pressed', set.has(v));
  }
  if (e.target.id === 'showTokenBtn') { $('mcpCfg').hidden = false; }
  if (e.target.id === 'copyTokenBtn' && navigator.clipboard) navigator.clipboard.writeText(state.token || '');
  if (e.target.id === 'copyCfgBtn' && navigator.clipboard) navigator.clipboard.writeText($('mcpCfg').textContent);
  if (e.target.id === 'logoutBtn') logout();
});
$('accountBody').addEventListener('submit', async (e) => {
  if (e.target.id !== 'accountForm') return;
  e.preventDefault();
  const city = $('accCity').value;
  const [lat, lng] = CITIES[city];
  const body = {
    diet: $('accDiet').value, allergens: state.user.allergens || [], city,
    address: $('accAddress').value.trim(), budget: Number($('accBudget').value || 500), lat, lng,
  };
  const r = await api('/api/me', { method: 'PATCH', body: JSON.stringify(body) });
  if (!r.ok) { $('accError').hidden = false; $('accError').textContent = 'Could not save your changes.'; return; }
  state.user = r.data;
  const cart = await api('/api/cart');
  if (cart.ok) { state.cart = cart.data; if (state.ticket === 'confirm' || state.ticket === 'high-value') state.ticket = 'cart'; }
  renderRules(); renderGreeting(); renderTicket(); renderAccount();
  announce('Account updated');
});

/* Restore session on load */
(async function init() {
  const saved = (() => { try { return localStorage.getItem('twiggy_token'); } catch { return null; } })();
  if (!saved) { showOnboardError(''); return; }
  state.token = saved;
  const me = await api('/api/me').catch(() => null);
  if (!me || !me.ok) { state.token = null; return; }
  state.user = me.data;
  const [cart, orders] = await Promise.all([api('/api/cart'), api('/api/orders')]);
  if (cart.ok) state.cart = cart.data;
  if (orders.ok) state.orders = orders.data.orders || [];
  loadHistory();
  showApp();
  await ensureDishInfo();
  const active = state.orders.find(o => !['DELIVERED', 'CANCELLED'].includes(o.status));
  if (active) {
    startTracking(active.order_id);
  } else if (state.orders.length) {
    state.activeOrder = state.orders[0];
    state.ticket = state.activeOrder.status === 'CANCELLED' ? 'cancelled' : 'tracker';
    renderTicket();
  }
})();
