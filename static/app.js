const $ = (id) => document.getElementById(id);
let token = localStorage.getItem('twiggy_token');
let profile = null;

const orderCards = {};
const CANCELLABLE = ['PLACED', 'ACCEPTED', 'PREPARING'];

function enableUi(on) {
  $('input').disabled = !on;
  $('sendBtn').disabled = !on;
  $('statusDot').classList.toggle('on', on);
  $('sessionText').textContent = on
    ? `Connected · ${profile.city} · ${profile.diet}`
    : 'No session yet';
}

async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  return fetch(path, { ...opts, headers });
}

async function loadProfile() {
  const r = await api('/api/me');
  if (!r.ok) throw new Error('Invalid token');
  profile = await r.json();
  const dd = (label, value) => `<dt>${label}</dt><dd>${value}</dd>`;
  $('profileBody').innerHTML =
    dd('Diet', profile.diet) +
    dd('Allergens', (profile.allergens || []).join(', ') || 'none') +
    dd('City', profile.city) +
    dd('Default budget', `₹${profile.budget}`);
  enableUi(true);
}

function renderCart(cart) {
  if (!cart || !cart.items || !cart.items.length) {
    $('cartBody').innerHTML = '<p class="muted">Cart is empty</p>';
    return;
  }
  const rows = cart.items.map(i =>
    `<div class="cart-item"><span>${escapeHtml(i.name)} × ${i.qty}${i.safe ? '' : ' ⚠️'}</span><span>₹${i.line_total}</span></div>`
  ).join('');
  const badge = cart.needs_approval ? '<span class="badge">>₹2,000 · needs approval</span>' : '';
  $('cartBody').innerHTML =
    `<div class="muted" style="margin-bottom:6px">${escapeHtml(cart.restaurant_name || '')}</div>` +
    rows +
    `<div class="cart-total"><span>Total${badge}</span><span>₹${cart.total}</span></div>`;
}

async function loadCart() {
  const r = await api('/api/cart');
  if (r.ok) renderCart(await r.json());
}

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function inlineMd(s) {
  return s
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+?)\*/g, '$1<em>$2</em>')
    .replace(/`([^`]+)`/g, '<code>$1</code>');
}

function renderMarkdown(text) {
  // Escape first (no raw HTML from the model), then apply safe inline/block rules.
  const lines = escapeHtml(text || '').split('\n');
  let html = '';
  let inList = false;
  for (const line of lines) {
    const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (bullet) {
      if (!inList) { html += '<ul>'; inList = true; }
      html += `<li>${inlineMd(bullet[1])}</li>`;
    } else {
      if (inList) { html += '</ul>'; inList = false; }
      if (heading) {
        const lvl = Math.min(heading[1].length + 1, 5);
        html += `<h${lvl} class="md-h">${inlineMd(heading[2])}</h${lvl}>`;
      } else if (!line.trim()) {
        html += '<div class="md-gap"></div>';
      } else {
        html += `<div>${inlineMd(line)}</div>`;
      }
    }
  }
  if (inList) html += '</ul>';
  return html;
}

function bubble(role, text = '') {
  const el = document.createElement('div');
  el.className = `msg ${role}`;
  el.textContent = text;
  $('messages').appendChild(el);
  $('messages').scrollTop = $('messages').scrollHeight;
  return el;
}

function resetActivity() {
  $('activityBody').innerHTML = '<p class="muted">No tool calls yet</p>';
}

function startActivity() {
  const box = $('activityBody');
  if (box.querySelector('.muted')) box.innerHTML = '';
  return box;
}

function appendActivityNote(text) {
  const el = document.createElement('div');
  el.className = 'muted';
  el.style.fontSize = '11px';
  el.textContent = text;
  $('activityBody').appendChild(el);
}

function card(parent, cls, text) {
  const el = document.createElement('div');
  el.className = cls;
  el.textContent = text;
  (parent || $('messages')).appendChild(el);
  $('messages').scrollTop = $('messages').scrollHeight;
  return el;
}

function shortResult(d) {
  if (d.summary) return d.summary;
  const res = d.result || {};
  if (res.error) return `Blocked: ${res.error}${res.reasons ? ' (' + res.reasons.join(', ') + ')' : ''}`;
  if (res.order) return `Order #${res.order.order_id} placed · ${res.order.status}`;
  if (res.confirmation_id) return `Confirmation ready · ₹${res.total}`;
  if (typeof res.total === 'number' && res.items) {
    const n = res.item_count ?? res.items.length;
    return `${n} item${n === 1 ? '' : 's'} · ₹${res.total} total`;
  }
  if (typeof res.count === 'number') return `${res.count} result${res.count === 1 ? '' : 's'}`;
  return 'ok';
}

function toolLabel(d) {
  if (d.label) return d.label;
  const a = d.args || {};
  const n = d.name;
  if (n === 'search_restaurants') {
    const bits = [a.cuisine, a.veg_only ? 'veg only' : '', a.max_price ? `under ₹${a.max_price}` : '',
      a.max_eta ? `within ${a.max_eta} min` : ''].filter(Boolean);
    return 'Search restaurants' + (bits.length ? ' · ' + bits.join(', ') : '');
  }
  if (n === 'get_menu') return `Open menu ${a.restaurant_id || ''}${a.only_safe ? ' · safe dishes only' : ''}`;
  if (n === 'add_to_cart') return `Add to cart · ${a.dish_id || '?'} × ${a.qty || 1}`;
  return (n || '').replace(/_/g, ' ');
}

async function readSSE(response, onEvent) {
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
}

function renderOrderCard(d) {
  const oid = d.order_id;
  if (!oid) return;
  let el = orderCards[oid];
  if (!el) {
    el = card(null, 'status-card', '');
    orderCards[oid] = el;
  }
  const canCancel = CANCELLABLE.includes(d.status);
  el.innerHTML =
    `<div><strong>Order #${oid}</strong> → <strong>${escapeHtml(d.status)}</strong>` +
    (d.total ? ` · ₹${d.total}` : '') +
    (canCancel ? ` <button class="ghost small cancel-btn" type="button">Cancel order</button>` : '') +
    `</div>`;
  if (canCancel) el.querySelector('.cancel-btn').onclick = () => cancelOrder(oid);
  $('messages').scrollTop = $('messages').scrollHeight;
}

async function cancelOrder(oid) {
  try {
    const r = await api(`/api/orders/${oid}/cancel`, { method: 'POST' });
    const d = await r.json();
    if (!r.ok) {
      alert(d.detail?.error ? `Cannot cancel: ${d.detail.error}` : 'Cannot cancel this order');
      return;
    }
    renderOrderCard(d);
    await loadCart();
  } catch (e) {
    alert(`Cancel failed: ${e.message}`);
  }
}

async function watchOrder(oid) {
  try {
    const r = await api(`/api/orders/${oid}/stream`);
    if (!r.ok || !r.body) return;
    await readSSE(r, ev => {
      if (ev.type === 'order_status') renderOrderCard(ev.data);
    });
  } catch { /* stream closed */ }
}

async function restoreActiveOrder() {
  try {
    const r = await api('/api/orders');
    if (!r.ok) return;
    const active = (await r.json()).orders.find(o => CANCELLABLE.includes(o.status));
    if (active) {
      renderOrderCard(active);
      watchOrder(active.order_id);
    }
  } catch { /* ignore */ }
}

async function sendMessage(text) {
  if (!token || !text.trim()) return;
  bubble('user', text);
  const reply = bubble('assistant', '');
  enableUi(false);

  try {
    const r = await api('/api/chat/stream', {
      method: 'POST',
      body: JSON.stringify({ message: text }),
    });
    const toolEls = [];

    await readSSE(r, ev => {
      const d = ev.data || {};
      if (ev.type === 'delta') {
        reply._raw = (reply._raw || '') + (d.text || '');
        reply.innerHTML = renderMarkdown(reply._raw);
        $('messages').scrollTop = $('messages').scrollHeight;
      }
      else if (ev.type === 'tool_call') {
        const el = document.createElement('div');
        el.className = 'tool';
        el.innerHTML = `<span class="name">⚙ ${escapeHtml(toolLabel(d))}</span>`;
        startActivity().appendChild(el);
        toolEls.push({ name: d.name, el, filled: false });
      } else if (ev.type === 'tool_result') {
        const entry = [...toolEls].reverse().find(x => x.name === d.name && !x.filled);
        if (entry) {
          entry.filled = true;
          const res = document.createElement('div');
          res.className = 'result' + (d.blocked || d.result?.error ? ' bad' : '');
          res.textContent = '→ ' + shortResult(d);
          entry.el.appendChild(res);
        }
      } else if (ev.type === 'cart') {
        renderCart(d);
      } else if (ev.type === 'preview') {
        const items = (d.items || []).map(i => `${i.name} × ${i.qty} (₹${i.price * i.qty})`).join(', ');
        card(reply, 'preview-card', `Cart preview: ${items} · Total ₹${d.total} · ETA ~${d.eta_minutes} min`);
      } else if (ev.type === 'order_status') {
        renderOrderCard(d);
      } else if (ev.type === 'error') {
        reply.classList.add('error');
        reply.textContent = `Error: ${d.message}`;
      } else if (ev.type === 'done') {
        if (d.tool_calls) {
          appendActivityNote(`${d.tool_calls} tool calls · ${d.usage?.total_tokens ?? 0} tokens`);
        }
        // Re-enable the composer immediately; live tracking uses its own stream.
        enableUi(true);
        if (d.order_id) watchOrder(d.order_id);
      }
    });
    if (!reply.textContent && !toolEls.length) reply.textContent = '(no response)';
    await loadCart();
  } catch (e) {
    reply.classList.add('error');
    reply.textContent = `Request failed: ${e.message}`;
  } finally {
    enableUi(true);
    $('input').focus();
  }
}

$('settingsBtn').onclick = () => $('settings').showModal();
$('cancelSettings').onclick = () => $('settings').close();
$('refreshCart').onclick = loadCart;
$('clearActivity').onclick = resetActivity;

$('sessionForm').onsubmit = async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const body = {
    diet: f.get('diet'),
    city: f.get('city'),
    budget: Number(f.get('budget') || 500),
    allergens: String(f.get('allergens') || '').split(',').map(s => s.trim()).filter(Boolean),
  };
  try {
    const r = await fetch('/api/eval/token', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const d = await r.json();
    if (!d.token) throw new Error(d.detail || 'Could not create session');
    token = d.token;
    localStorage.setItem('twiggy_token', token);
    await loadProfile();
    await loadCart();
    resetActivity();
    $('settings').close();
    $('input').focus();
  } catch (err) {
    alert(err.message);
  }
};

$('composer').onsubmit = (e) => {
  e.preventDefault();
  const text = $('input').value;
  $('input').value = '';
  sendMessage(text);
};

$('suggestions').onclick = (e) => {
  const btn = e.target.closest('button[data-msg]');
  if (btn && token) sendMessage(btn.dataset.msg);
  else if (btn) $('settings').showModal();
};

if (token) {
  loadProfile()
    .then(() => loadCart())
    .then(restoreActiveOrder)
    .catch(() => { token = null; localStorage.removeItem('twiggy_token'); enableUi(false); });
}
