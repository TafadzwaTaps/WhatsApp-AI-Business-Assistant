/* ═══════════════════════════════════════════════════════════
   WaziBot Inbox — inbox.js
   All original functionality preserved + mobile/theme enhancements
   ═══════════════════════════════════════════════════════════ */

'use strict';

// BUILD MARKER — confirms this deployed file includes the apiFetch header-merge fix
// (added 2026-06-12). If "Handoff failed: Unauthorized" recurs, open browser
// console and confirm this line prints — if it doesn't, the deployed inbox.js
// is stale and needs to be re-uploaded.
console.info('[inbox.js] build 2026-06-12-authfix-1 loaded');

/* ── CONFIG & SESSION ───────────────────────────────────── */
const API = 'https://wazibothq.com';

// Support both key names (dashboard saves as wazi_token / wazi_business_id)
let token = localStorage.getItem('wazi_token') || localStorage.getItem('wazibot_token');
const bizId = parseInt(
  localStorage.getItem('wazi_business_id') ||
  localStorage.getItem('wazibot_biz_id') || '0'
);

if (!token) { window.location.href = '/dashboard'; }

/* ── STATE ──────────────────────────────────────────────── */
let allConversations  = [];
let currentCustomerId = null;
let currentPhone      = null;
let msgOffset         = 0;
const msgLimit        = 50;
let hasMoreMessages   = false;
let wsConn            = null;
let activeFilter      = 'all';
let sidebarOpen       = false;

/* ── THEME ──────────────────────────────────────────────── */
function applyTheme(theme) {
  document.body.classList.toggle('light', theme === 'light');
  const btn = document.getElementById('theme-toggle');
  if (btn) btn.textContent = theme === 'light' ? '🌙' : '☀️';
  localStorage.setItem('wazi_inbox_theme', theme);
}

function toggleTheme() {
  const current = document.body.classList.contains('light') ? 'light' : 'dark';
  applyTheme(current === 'light' ? 'dark' : 'light');
}

function initTheme() {
  const saved = localStorage.getItem('wazi_inbox_theme') ||
                (window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
  applyTheme(saved);
}

/* ── MOBILE SIDEBAR ─────────────────────────────────────── */
function openSidebar() {
  sidebarOpen = true;
  const sidebar = document.getElementById('sidebar');
  const overlay = document.getElementById('sidebar-overlay');
  if (sidebar) sidebar.classList.add('open');
  if (overlay) overlay.classList.add('open');
}

function closeSidebar() {
  sidebarOpen = false;
  const sidebar = document.getElementById('sidebar');
  const overlay = document.getElementById('sidebar-overlay');
  if (sidebar) sidebar.classList.remove('open');
  if (overlay) overlay.classList.remove('open');
}

function toggleSidebar() {
  sidebarOpen ? closeSidebar() : openSidebar();
}

/* ── API HELPER ─────────────────────────────────────────── */
// ── Outage banner (shown when the server is unreachable / 502-504) ─────────
function _showOutageBanner() {
  try {
    if (document.getElementById('outage-banner')) return;
    const b = document.createElement('div');
    b.id = 'outage-banner';
    b.setAttribute('role', 'alert');
    b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:99999;background:#f59e0b;color:#1a1200;' +
      'padding:10px 16px;text-align:center;font:600 13px Arial,sans-serif;';
    b.textContent = '⚠️ System experiencing issues — our technicians are working on it. We\'ll reconnect automatically.';
    document.body.appendChild(b);
  } catch (_) {}
}
function _hideOutageBanner() {
  try { const b = document.getElementById('outage-banner'); if (b) b.remove(); } catch (_) {}
}

// Shared refresh: one request at a time, shared by every caller (the dashboard rotates the same
// refresh token, so always send the newest one from storage). Returns true when `token` is fresh.
let _refreshPromise = null;
function _inboxRefresh() {
  if (_refreshPromise) return _refreshPromise;
  const rt = localStorage.getItem('wazi_refresh');
  if (!rt) return Promise.resolve(false);
  _refreshPromise = (async () => {
    try {
      const post = (r) => fetch(API + '/auth/refresh', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: r }),
      });
      let res = await post(rt);
      if (!res.ok) {
        // Another tab (the dashboard) may have rotated the single refresh token: retry once with it.
        const latest = localStorage.getItem('wazi_refresh');
        if (latest && latest !== rt) res = await post(latest);
      }
      if (!res.ok) return false;
      const d = await res.json().catch(() => null);
      if (!d || !d.access_token) return false;
      token = d.access_token;
      localStorage.setItem('wazi_token', token);
      if (d.refresh_token) localStorage.setItem('wazi_refresh', d.refresh_token);
      return true;
    } catch (_) { return false; }
    finally { setTimeout(() => { _refreshPromise = null; }, 0); }
  })();
  return _refreshPromise;
}

const _API_TIMEOUT_MS = 30000;

async function apiFetch(path, opts = {}, _retried = false) {
  // Merge headers properly: object spread (...opts) would otherwise REPLACE the entire headers
  // object if opts.headers is set, silently dropping the Authorization header.
  const mergedHeaders = {
    'Content-Type': 'application/json',
    'Authorization': `Bearer ${token}`,
    ...(opts.headers || {}),
  };
  // A hung request must not leave the UI waiting forever.
  const ctrl = opts.signal ? null : new AbortController();
  const timer = ctrl ? setTimeout(() => ctrl.abort(), _API_TIMEOUT_MS) : null;
  const finalOpts = { ...opts, headers: mergedHeaders, ...(ctrl ? { signal: ctrl.signal } : {}) };

  try {
    const res = await fetch(API + path, finalOpts);

    if (res.status === 401) {
      // The access token lasts an hour: try ONE silent refresh before sending the user away.
      if (!_retried && await _inboxRefresh()) return apiFetch(path, opts, true);
      let detail = '';
      try { const e = await res.json(); detail = e.detail || ''; } catch {}
      console.error('[apiFetch] 401 Unauthorized', path, finalOpts.method || 'GET', detail || '(none)');
      window.location.href = '/dashboard';
      throw new Error('Unauthorized' + (detail ? `: ${detail}` : ''));
    }
    if (res.status === 502 || res.status === 503 || res.status === 504) {
      _showOutageBanner();
      throw new Error('System is experiencing issues — our technicians are working on it. Please try again shortly.');
    }
    _hideOutageBanner();
    if (res.status === 429) {
      throw new Error('Too many requests — please wait a moment and try again.');
    }
    if (!res.ok) {
      let msg = res.statusText || 'API error';
      try { const e = await res.json(); msg = (typeof e.detail === 'string' ? e.detail : (e.detail && e.detail.message)) || msg; } catch {}
      console.error('[apiFetch] error', path, res.status, msg);
      throw new Error(msg);
    }
    if (res.status === 204) return null;
    const body = await res.text();
    if (!body) return null;
    try { return JSON.parse(body); }
    catch { throw new Error('The server sent an unexpected response. Please try again.'); }
  } catch (err) {
    if (err && err.name === 'AbortError') throw new Error('The request timed out. Please check your connection and try again.');
    if (err.message && err.message.startsWith('Unauthorized')) throw err;
    if (err instanceof TypeError) { _showOutageBanner(); throw new Error('System is experiencing issues — our technicians are working on it. Please try again shortly.'); }
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/* ── WEBSOCKET ──────────────────────────────────────────── */
// Reconnect with exponential backoff and jitter; one socket at a time; the heartbeat is cleared on
// close; after a reconnect the conversation list and the open chat are re-synced so nothing sent
// during the outage is missed (the existing id-based dedup keeps redelivered events from doubling).
let _wsTimer = null, _wsAttempt = 0, _wsHeartbeat = null, _wsEverOpened = false, _wsStopped = false;

function _wsScheduleReconnect(refused) {
  if (_wsStopped || _wsTimer) return;
  const base = refused ? 30000 : Math.min(30000, 1000 * Math.pow(2, _wsAttempt));
  const delay = base + Math.floor(Math.random() * 1000);
  _wsAttempt = Math.min(_wsAttempt + 1, 10);
  _wsTimer = setTimeout(() => { _wsTimer = null; connectWS(); }, delay);
}

function connectWS() {
  if (!bizId || _wsStopped) return;
  if (document.hidden && _wsEverOpened) { _wsScheduleReconnect(false); return; }   // reconnect when the tab is back
  if (wsConn && (wsConn.readyState === WebSocket.CONNECTING || wsConn.readyState === WebSocket.OPEN)) return;

  // The token is sent as the FIRST message, never in the URL (URLs end up in proxy logs and
  // browser history). The server closes the socket if no valid auth frame arrives within 5 s.
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const sock = new WebSocket(`${proto}//${location.host}/ws/chat/${bizId}`);
  wsConn = sock;

  sock.onopen = () => {
    try { sock.send(JSON.stringify({ type: 'auth', token: token })); }
    catch (e) { console.warn('WS auth send failed'); }
    setWsStatus('live', 'Live');
    const wasReconnect = _wsEverOpened;
    _wsEverOpened = true;
    _wsAttempt = 0;
    // Heartbeat every 25 s; only one timer ever exists
    if (_wsHeartbeat) clearInterval(_wsHeartbeat);
    _wsHeartbeat = setInterval(() => {
      if (wsConn === sock && sock.readyState === WebSocket.OPEN) sock.send(JSON.stringify({ type: 'ping' }));
    }, 25000);
    if (wasReconnect) _resyncAfterReconnect();
  };

  sock.onclose = async (ev) => {
    if (_wsHeartbeat) { clearInterval(_wsHeartbeat); _wsHeartbeat = null; }
    if (wsConn !== sock) return;                      // a newer socket already replaced this one
    setWsStatus('dead', 'Reconnecting…');
    const code = ev && ev.code;
    if (code === 4001) {
      // Auth rejected: usually an expired access token. Refresh it once; if that fails the session
      // is over, so stop retrying and send the user to sign in instead of looping forever.
      if (await _inboxRefresh()) { _wsAttempt = 0; _wsScheduleReconnect(false); return; }
      _wsStopped = true;
      setWsStatus('dead', 'Signed out');
      window.location.href = '/dashboard';
      return;
    }
    // 4003 = origin refused, 4008 = connection limit: back off much further
    _wsScheduleReconnect(code === 4003 || code === 4008);
  };

  sock.onmessage = (event) => {
    try {
      const payload = JSON.parse(event.data);
      if (payload.type === 'pong') return;

      if (payload.event === 'new_message') {
        const { customer_id, message } = payload;

        // Realtime channels can redeliver the same event more than once.
        // Dedup once, here, by the stable message id — shared by BOTH the
        // chat-bubble path and the sidebar-preview/unread-count path below,
        // so a redelivered event can't double-render a bubble OR
        // double-increment an unread badge.
        const isDupe = _isDuplicateRealtimeMsg(message);

        // If this conversation is currently open, merge the message in.
        if (customer_id === currentCustomerId && message && !isDupe) {
          const container = document.getElementById('chat-messages');
          const wasNearBottom = _isNearBottom(container);

          if (!_reconcileOptimisticBubble(message)) {
            appendBubble(message);
          }

          if (wasNearBottom) {
            scrollToBottomAndClearIndicator();
          } else {
            _pendingNewMsgCount += 1;
            _showNewMessageIndicator(_pendingNewMsgCount);
          }

          if (message.direction === 'incoming') markRead().catch(() => {});
        }

        // Update this conversation's row in-place and move it to the top
        // of the sidebar — no full reload/refetch needed for the common
        // case, so the list doesn't flicker or lose scroll position on
        // every incoming message. Falls back to a real reload only when
        // this is a brand-new conversation we don't have locally yet.
        if (message && !isDupe) {
          _applyRealtimeUpdateToSidebar(customer_id, message);
        } else if (!message) {
          loadConversations(false).catch(() => {});
        }
      }
    } catch (err) {
      console.warn('WS parse error:', err);
    }
  };

  sock.onerror = () => { try { sock.close(); } catch (_) {} };
}

function _resyncAfterReconnect() {
  loadConversations(false).catch(() => {});
  if (currentCustomerId) loadMessages(currentCustomerId, true).catch(() => {});
}

// Realtime/WebSocket delivery can redeliver the same event more than
// once (reconnect-replay, at-least-once delivery, etc). Track recently
// seen message ids so a redelivered "new_message" event is recognized
// as a duplicate everywhere it matters — both the open chat's bubble
// list and the sidebar's preview/unread count — not just wherever the
// DOM happens to still show the earlier render. Deliberately keyed by
// the message's own id (a stable identifier), never by text content:
// two genuinely different messages can legitimately have identical text.
const _seenRealtimeMsgIds = new Set();
const _SEEN_MSG_ID_CAP = 500;

function _isDuplicateRealtimeMsg(message) {
  if (!message || message.id == null) return false; // no stable id -> can't dedupe safely
  const key = String(message.id);

  // Belt-and-braces: also check the live DOM, since a normal REST fetch
  // (e.g. loadMessages() running moments before this WS event arrives)
  // can render a message this Set never saw come through the socket.
  const inDom = document.querySelector(`#chat-messages [data-msg-id="${CSS.escape(key)}"]`);

  if (_seenRealtimeMsgIds.has(key) || inDom) {
    _seenRealtimeMsgIds.add(key); // cheap to catch next time even without a DOM query
    return true;
  }

  _seenRealtimeMsgIds.add(key);
  if (_seenRealtimeMsgIds.size > _SEEN_MSG_ID_CAP) {
    // Evict oldest (Set preserves insertion order) — bounded memory,
    // no unbounded growth over a long-running inbox session.
    _seenRealtimeMsgIds.delete(_seenRealtimeMsgIds.values().next().value);
  }
  return false;
}

function setWsStatus(cls, label) {
  const dot = document.getElementById('ws-dot');
  const lbl = document.getElementById('ws-label');
  if (dot) dot.className = 'ws-dot ' + cls;
  if (lbl) lbl.textContent = label;
}

/* ── U5: triage helpers (pure) ──────────────────────────── */
let triageMode = 'all';          // 'all' | 'human' | 'ai'
const _handoffMeta = {};         // customerId -> { reason, priority }

function classifyConversation(c) {
  c = c || {};
  const inHandoff = !!c.in_handoff || c.handoff_state === 'human_handoff';
  const awaiting  = (c.unread_count || 0) > 0 && c.last_direction !== 'outgoing';
  return (inHandoff || awaiting) ? 'human' : 'ai';
}

function filterConversations(list, mode) {
  const arr = Array.isArray(list) ? list : [];
  if (mode !== 'human' && mode !== 'ai') return arr;
  return arr.filter(c => classifyConversation(c) === mode);
}

function countConversations(list) {
  const arr = Array.isArray(list) ? list : [];
  const human = filterConversations(arr, 'human').length;
  return { all: arr.length, human, ai: arr.length - human };
}

function updateTriageUI(counts) {
  ['all', 'human', 'ai'].forEach(m => {
    const b = document.getElementById('triage-' + m);
    const n = document.getElementById('triage-count-' + m);
    if (n && counts) n.textContent = String(counts[m]);
    if (b) {
      b.classList.toggle('active', triageMode === m);
      b.setAttribute('aria-pressed', triageMode === m ? 'true' : 'false');
    }
  });
}

function setTriage(mode) {
  triageMode = (mode === 'human' || mode === 'ai') ? mode : 'all';
  renderContacts(allConversations);
}

function updateHandoffStateLine(isHandoff) {
  const el = document.getElementById('chat-state-line');
  if (!el) return;
  el.classList.toggle('is-human', !!isHandoff);
  el.textContent = isHandoff
    ? 'You are handling this chat — AI paused'
    : 'AI is handling this chat';
}

/* ── CONVERSATIONS SIDEBAR ──────────────────────────────── */
async function loadConversations(showSkeleton = true) {
  try {
    if (showSkeleton) showSkeletons();
    const unread = activeFilter === 'unread';
    const raw = await apiFetch(`/chat/conversations?unread_only=${unread}`);
    allConversations = Array.isArray(raw) ? raw
      : (raw && Array.isArray(raw.data)) ? raw.data : [];
    renderContacts(allConversations);
  } catch (e) {
    const list = document.getElementById('contact-list');
    if (list) {
      list.innerHTML = `<div class="empty-state" style="color:var(--red)">⚠ ${escHtml(e.message)}</div>`;
    }
  }
}

function showSkeletons() {
  const list = document.getElementById('contact-list');
  if (!list) return;
  list.innerHTML = `
    <div class="skeleton-list">
      ${[1,2,3,4].map(() => `
        <div class="skeleton-item">
          <div class="skeleton skeleton-avatar"></div>
          <div class="skeleton-lines">
            <div class="skeleton skeleton-line-a"></div>
            <div class="skeleton skeleton-line-b"></div>
          </div>
        </div>`).join('')}
    </div>`;
}

function renderContacts(convos) {
  const searchEl = document.getElementById('search-input');
  const list = document.getElementById('contact-list');
  if (!list) return;

  const q    = searchEl ? searchEl.value.trim().toLowerCase() : '';
  const safe = Array.isArray(convos) ? convos : [];

  // Update topbar unread badge on every render
  const totalUnread = safe.reduce((s, c) => s + (c.unread_count || 0), 0);
  const badge = document.getElementById('topbar-unread');
  if (badge) {
    if (totalUnread > 0) {
      badge.textContent = totalUnread > 99 ? '99+' : String(totalUnread);
      badge.style.display = 'inline-flex';
    } else {
      badge.style.display = 'none';
    }
    document.title = totalUnread > 0 ? `(${totalUnread}) WaziBot — Inbox` : 'WaziBot — Inbox';
  }

  let filtered = safe;
  // Handoff filter
  if (activeFilter === 'handoff') {
    filtered = safe.filter(c => c.in_handoff || c.handoff_state === 'human_handoff');
  } else if (activeFilter === 'unread') {
    filtered = safe.filter(c => (c.unread_count || 0) > 0);
  } else if (activeFilter === 'recent') {
    filtered = filtered.slice(0, 20);
  }
  // U5: triage chips (counts reflect the loaded list, before search)
  updateTriageUI(countConversations(safe));
  filtered = filterConversations(filtered, triageMode);
  // Full-text search: phone + customer_name + last_message
  const search = q;
  if (search) {
    filtered = filtered.filter(c =>
      (c.phone         || '').toLowerCase().includes(search) ||
      (c.customer_name || '').toLowerCase().includes(search) ||
      (c.last_message  || '').toLowerCase().includes(search)
    );
  }

  if (!filtered.length && !search && triageMode !== 'all' && safe.length) {
    const human = triageMode === 'human';
    list.innerHTML = `<div class="empty-state">
      <div class="empty-state-icon" aria-hidden="true"><svg class="ic" aria-hidden="true" focusable="false"><use href="#i-${human ? 'user' : 'chat'}"/></svg></div>
      <div class="empty-state-title">${human ? 'Nothing needs you right now' : 'AI is not handling any chats'}</div>
      <div class="empty-state-hint">${human ? 'No chats are waiting for a human reply.' : 'Every chat is waiting on a person.'}</div>
    </div>`;
    return;
  }
  if (!filtered.length) {
    const emptyMsg = search
      ? `No results for "<strong>${escHtml(search)}</strong>"`
      : activeFilter === 'handoff' ? '🟢 No conversations in handoff mode'
      : activeFilter === 'unread'  ? '✅ All caught up — no unread messages'
      : 'No conversations yet';
    list.innerHTML = `<div class="empty-state">${emptyMsg}</div>`;
    return;
  }

  // Build via fragment — avoids full innerHTML reparse
  const frag = document.createDocumentFragment();
  filtered.forEach(c => {
    const div = document.createElement('div');
    div.className = 'contact-item' + (c.customer_id === currentCustomerId ? ' active' : '');
    div.dataset.customerId = c.customer_id;
    div.setAttribute('role', 'button'); div.tabIndex = 0;
    div.onclick = () => openChat(c.customer_id, c.phone || '', c.last_seen || '');
    const isHandoff = c.in_handoff || c.handoff_state === 'human_handoff';
    div.className = ['contact-item',
      c.customer_id === currentCustomerId ? 'active' : '',
      isHandoff ? 'handoff-active' : '',
      classifyConversation(c) === 'human' ? 'needs-human' : '',
    ].filter(Boolean).join(' ');
    const _reason = String(c.handoff_reason || (_handoffMeta[c.customer_id] || {}).reason || '');
    const statusChip = isHandoff
      ? `<span class="status-chip is-human"><svg class="ic" aria-hidden="true" focusable="false"><use href="#i-user"/></svg>Human</span>`
        + (_reason ? `<span class="status-chip reason" title="${escHtml(_reason)}">${escHtml(_reason)}</span>` : '')
      : `<span class="status-chip is-ai"><span class="status-dot" aria-hidden="true"></span>AI</span>`;

    // Highlight search match in phone display.
    // Security fix: this used to run the <mark> replace on the RAW phone
    // string and only escHtml() the no-match path, leaving the non-
    // matched portion of rawPhone inserted into innerHTML unescaped
    // whenever `search` was active. Escaping first and only then adding
    // the <mark> wrapper (matching within the already-escaped string,
    // safe here since the search highlight only needs to find the typed
    // substring, not interpret HTML) closes that gap for any value this
    // field might ever hold.
    const rawPhone = c.phone || '—';
    const escapedPhone = escHtml(rawPhone);
    const displayPhone = search
      ? escapedPhone.replace(new RegExp('(' + search.replace(/[.*+?^${}()|[\]\\]/g,'\\$&') + ')', 'gi'),
          '<mark style="background:rgba(34,197,94,0.25);border-radius:2px;color:inherit;">$1</mark>')
      : escapedPhone;

    div.innerHTML = `
      <div class="contact-avatar" aria-hidden="true">${isHandoff ? '<svg class="ic ic-red" aria-hidden="true" focusable="false"><use href="#i-dot"/></svg>' : '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-user"/></svg>'}</div>
      <div class="contact-info">
        <div class="contact-phone">${displayPhone}</div>
        <div class="contact-preview">${c.last_direction === 'outgoing' ? '🤖 ' : ''}${escHtml(formatMessagePreview(c.last_message))}</div>
        <div class="contact-status">${statusChip}</div>
      </div>
      <div class="contact-meta">
        <div class="contact-time">${formatTime(c.last_message_at)}</div>
        ${(c.unread_count || 0) > 0 ? `<div class="unread-badge">${(c.unread_count||0) > 99 ? '99+' : c.unread_count}</div>` : ''}
      </div>`;
    frag.appendChild(div);
  });

  list.innerHTML = '';
  list.appendChild(frag);
}

// Applies a realtime "new_message" event directly to the in-memory
// conversation list — updates the preview/timestamp/unread count for the
// affected conversation and moves it to the top, then re-renders from
// local state. This is what lets the sidebar reorder instantly on every
// message without a network round-trip or reloading/flickering the
// whole list. Falls back to a real fetch only for a conversation we
// don't know about yet (a brand-new customer).
function _applyRealtimeUpdateToSidebar(customerId, message) {
  const idx = allConversations.findIndex(c => c.customer_id === customerId);
  if (idx === -1) {
    loadConversations(false).catch(() => {});
    return;
  }

  const conv = allConversations[idx];
  conv.last_message    = message.text || conv.last_message;
  conv.last_direction   = message.direction || conv.last_direction;
  conv.last_message_at  = message.created_at || new Date().toISOString();
  conv.last_status      = message.status || conv.last_status;

  // Unread only increments for genuinely-new incoming messages on a
  // conversation the user isn't currently looking at — opening a
  // conversation (markRead) is what resets it, never just receiving one.
  if (message.direction === 'incoming' && customerId !== currentCustomerId) {
    conv.unread_count = (conv.unread_count || 0) + 1;
  }

  // Move to top — matches the backend's own "latest activity first" sort,
  // so this stays consistent with what a fresh loadConversations() would
  // return.
  allConversations.splice(idx, 1);
  allConversations.unshift(conv);

  renderContacts(allConversations);
}

const filterContacts = (() => { let tm = null; return function (val) { clearTimeout(tm); tm = setTimeout(() => renderContacts(allConversations), 150); }; })();

function setFilter(f) {
  activeFilter = f;
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  const fb = document.getElementById('filter-' + f);
  if (fb) fb.classList.add('active');
  loadConversations(false).catch(() => {});
}

/* ── OPEN CHAT ──────────────────────────────────────────── */
async function openChat(customerId, phone, lastSeen) {
  if (!customerId || !phone) return;

  currentCustomerId = customerId;
  currentPhone      = phone;
  msgOffset         = 0;

  // On mobile: close sidebar when opening a chat
  if (window.innerWidth < 900) closeSidebar();

  // Show active-chat panel
  const noSel = document.getElementById('no-selection');
  if (noSel) noSel.style.display = 'none';

  const ac = document.getElementById('active-chat');
  if (!ac) return;
  ac.style.display       = 'flex';
  ac.style.flexDirection = 'column';
  ac.style.overflow      = 'hidden';
  ac.style.flex          = '1';
  ac.style.minHeight     = '0'; /* desktop fix: flex child must shrink for inner scroll */

  const phoneEl  = document.getElementById('chat-phone');
  if (phoneEl)  phoneEl.textContent = phone;

  const statusEl = document.getElementById('chat-status');
  if (statusEl) statusEl.textContent = lastSeen ? `Last seen ${formatTime(lastSeen)}` : 'Customer';

  // Highlight active contact in sidebar
  document.querySelectorAll('.contact-item').forEach(el => {
    el.classList.toggle('active', parseInt(el.dataset.customerId) === customerId);
  });

  // Clear + load messages
  const msgContainer = document.getElementById('chat-messages');
  if (msgContainer) {
    msgContainer.innerHTML =
      '<div style="text-align:center;padding:28px;font-family:var(--mono);font-size:11px;color:var(--text-dim)">Loading…</div>';
  }

  const lmBtn = document.getElementById('load-more-btn');
  if (lmBtn) lmBtn.style.display = 'none';

  // Fresh conversation view: no pending "new message" backlog, and make
  // sure the scroll listener that drives it is attached (idempotent).
  _hideNewMessageIndicator();
  _attachScrollListener();

  await loadMessages(customerId, true);
  await markRead();
  // Load handoff state for this customer
  await loadHandoffState(customerId);
}

/* ── HANDOFF STATE ───────────────────────────────────────── */
let currentHandoffState = false;

async function loadHandoffState(customerId) {
  if (!customerId) return;
  try {
    const data = await apiFetch('/chat/handoff/pending');
    const pending = Array.isArray(data)
      ? data
      : (data && Array.isArray(data.data) ? data.data : []);
    const ids = pending.map(h => h.customer_id || h.id);
    currentHandoffState = ids.includes(customerId);
  } catch (_) {
    currentHandoffState = false;
  }
  updateHandoffUI(currentHandoffState);
}

function updateHandoffUI(isHandoff) {
  const btn     = document.getElementById('handoff-btn');
  const banner  = document.getElementById('handoff-banner');
  const bannerT = document.getElementById('handoff-banner-text');
  const bannerB = document.querySelector('.handoff-banner-btn');
  const input   = document.getElementById('send-input');
  const sbtn    = document.getElementById('send-btn');

  if (btn) {
    btn.textContent = isHandoff ? '👤 Agent' : '🤖 AI';
    btn.title       = isHandoff ? 'Switch back to AI mode' : 'Pause AI — take over';
    btn.style.color           = isHandoff ? 'var(--amber, #f59e0b)' : '';
    btn.style.borderColor     = isHandoff ? 'var(--amber, #f59e0b)' : '';
  }
  if (banner)  banner.style.display = isHandoff ? 'flex' : 'none';
  if (bannerT) {
    if (isHandoff) {
      const agentName = localStorage.getItem('wazibot_username') || 'You';
      bannerT.textContent = `🔴 Human agent mode — ${agentName} is replying directly. AI is paused.`;
    } else {
      bannerT.textContent = '';
    }
  }
  if (bannerB) bannerB.textContent  = isHandoff ? '▶ Resume AI' : '⏸ Pause AI';
  if (input)   input.style.borderColor  = isHandoff ? 'rgba(245,158,11,0.6)' : '';
  if (sbtn)    sbtn.style.background    = isHandoff ? '#f59e0b' : '';

  // These quick actions send messages to the customer or change payment/
  // order state directly, bypassing the AI — only safe to use once a human
  // agent has actually taken over this conversation (handoff on). While
  // the AI is still handling replies, these stay visible but disabled so
  // an agent doesn't fire a manual nudge that collides with what the bot
  // is already saying.
  document.querySelectorAll('.qa-btn[data-requires-handoff]').forEach(btn => {
    if (!btn.dataset.originalTitle) btn.dataset.originalTitle = btn.title;
    btn.disabled = !isHandoff;
    btn.title = isHandoff
      ? btn.dataset.originalTitle
      : `${btn.dataset.originalTitle} — switch to 👤 Agent mode first`;
  });
  updateHandoffStateLine(isHandoff);
}

async function toggleHandoff() {
  if (!currentCustomerId) return;
  const btn = document.getElementById('handoff-btn');
  if (btn) btn.disabled = true;
  try {
    if (currentHandoffState) {
      await apiFetch(`/chat/handoff/${currentCustomerId}/release`, { method: 'POST' });
      currentHandoffState = false;
      showToast('✅ AI mode resumed — bot is handling replies again');
    } else {
      await apiFetch(`/chat/handoff/${currentCustomerId}/request`, { method: 'POST' });
      currentHandoffState = true;
      showToast('👤 Agent mode — AI paused. You are in control.');
    }
    updateHandoffUI(currentHandoffState);
    loadConversations(false).catch(() => {});
  } catch (e) {
    showToast('Handoff toggle failed: ' + e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ── DELETE CONVERSATION (CRUD) ──────────────────────────── */
function confirmDeleteConversation() {
  if (!currentCustomerId || !currentPhone) return;
  if (!confirm(`Delete all messages with ${currentPhone}?

This removes the conversation from your inbox. Cannot be undone.`)) return;
  deleteConversation(currentCustomerId);
}

async function deleteConversation(customerId) {
  try {
    await apiFetch(`/chat/conversations/${customerId}`, { method: 'DELETE' });
    showToast('🗑 Conversation deleted');
    allConversations = allConversations.filter(c => c.customer_id !== customerId);
    renderContacts(allConversations);
    currentCustomerId = null;
    currentPhone      = null;
    const noSel = document.getElementById('no-selection');
    const ac    = document.getElementById('active-chat');
    if (noSel) noSel.style.display = 'flex';
    if (ac)    ac.style.display    = 'none';
  } catch (e) {
    showToast('Delete failed: ' + e.message, true);
  }
}

/* ── LOAD MESSAGES ──────────────────────────────────────── */
async function loadMessages(customerId, reset = false) {
  if (reset) msgOffset = 0;

  const container = document.getElementById('chat-messages');
  // Preserve scroll position when prepending OLDER messages (pagination):
  // capture height/scrollTop before the DOM changes, then restore the
  // user's visual anchor after — otherwise inserting content above the
  // current scroll position silently yanks the view down by that height.
  const prevScrollHeight = (!reset && container) ? container.scrollHeight : 0;
  const prevScrollTop    = (!reset && container) ? container.scrollTop    : 0;

  try {
    const data = await apiFetch(`/chat/messages/${customerId}?limit=${msgLimit}&offset=${msgOffset}`);
    const msgs = (data && Array.isArray(data.messages)) ? data.messages : [];

    if (!container) return;

    const lmBtn = document.getElementById('load-more-btn');

    if (reset) {
      if (lmBtn && lmBtn.parentNode === container) container.removeChild(lmBtn);
      container.innerHTML = '';
      if (lmBtn) {
        lmBtn.style.display = 'none';
        container.appendChild(lmBtn);
      }
    }

    if (msgs.length === 0 && reset) {
      container.innerHTML =
        '<div style="text-align:center;padding:48px 20px;font-family:var(--mono);font-size:12px;color:var(--text-dim)">No messages yet — say hello! 👋</div>';
      return;
    }

    const frag = document.createDocumentFragment();
    msgs.forEach(m => frag.appendChild(createBubble(m)));

    if (reset) {
      container.appendChild(frag);
    } else {
      const anchor = lmBtn && lmBtn.nextSibling ? lmBtn.nextSibling : (container.children[1] || null);
      container.insertBefore(frag, anchor);
    }

    hasMoreMessages = msgs.length === msgLimit;
    if (lmBtn) lmBtn.style.display = hasMoreMessages ? 'block' : 'none';

    if (reset) {
      scrollToBottom();
    } else if (container) {
      // Restore the pre-load anchor: new content was inserted above the
      // old scrollTop, so grow scrollTop by exactly however much taller
      // the container just became.
      container.scrollTop = prevScrollTop + (container.scrollHeight - prevScrollHeight);
    }

  } catch (e) {
    if (!reset) {
      // Older page failed: keep what is on screen and let "load more" retry the same page.
      msgOffset = Math.max(0, msgOffset - msgLimit);
      showToast('Could not load older messages: ' + e.message, true);
      return;
    }
    if (container) {
      container.innerHTML =
        `<div style="text-align:center;padding:20px;font-family:var(--mono);font-size:12px;color:var(--red)">⚠ ${escHtml(e.message)}</div>`;
    }
  }
}

async function loadMoreMessages() {
  if (!currentCustomerId) return;
  msgOffset += msgLimit;
  await loadMessages(currentCustomerId, false);
}

/* ── BUBBLES ────────────────────────────────────────────── */
function createBubble(msg) {
  const text = safeText(msg.text);
  const rawDir = (msg.direction || '');
  const isBroadcast = text.startsWith('[BROADCAST]');
  const dir = rawDir.startsWith('in') ? 'incoming' : 'outgoing';

  // Determine sender type for visual differentiation
  // sender_type: "ai" = bot reply, "agent" = human agent reply, undefined = customer
  const senderType = msg.sender_type || (dir === 'outgoing' ? 'ai' : 'customer');
  const isAgentMsg  = senderType === 'agent';
  const isAiMsg     = senderType === 'ai';

  const div = document.createElement('div');
  div.className = [
    'msg',
    dir,
    isBroadcast ? 'broadcast' : '',
    isAgentMsg  ? 'msg-agent' : '',
    isAiMsg     ? 'msg-ai'    : '',
  ].filter(Boolean).join(' ');
  div.dataset.msgId     = msg.id || '';
  div.dataset.senderType = senderType;

  const displayText = isBroadcast
    ? '📢 ' + escHtml(text.replace('[BROADCAST] ', ''))
    : escHtml(text);

  // Sender label: shown above agent messages so staff can identify themselves.
  // Format: "👤 Sarah (Customer Support)" — the role suffix is generic and
  // always shown for agent messages so customers always know they're
  // talking to a human, never confusing it with the AI.
  const senderLabel = isAgentMsg
    ? `<div class="msg-sender-label">👤 ${escHtml(msg.sender_name || 'Agent')} <span class="msg-sender-role">(Customer Support)</span></div>`
    : isAiMsg && dir === 'outgoing'
    ? `<div class="msg-sender-label msg-ai-label">🤖 AI</div>`
    : '';

  div.innerHTML = `
    ${senderLabel}
    <div class="bubble">${displayText}</div>
    <div class="msg-meta">
      <span class="msg-time">${formatTime(msg.created_at)}</span>
      ${dir === 'outgoing' ? `<span class="msg-status ${escHtml(msg.status || 'sent')}"></span>` : ''}
    </div>`;
  return div;
}

function appendBubble(msg) {
  const container = document.getElementById('chat-messages');
  if (!container) return null;
  const el = createBubble(msg);
  container.appendChild(el);
  return el;
}

/* ── SEND MESSAGE ───────────────────────────────────────── */
async function sendMessage() {
  if (!currentCustomerId) return;
  const input   = document.getElementById('send-input');
  const sendBtn = document.getElementById('send-btn');
  if (!input || !sendBtn) return;

  const text = input.value.trim();
  if (!text) return;

  input.value = '';
  input.style.height = 'auto';
  sendBtn.disabled = true;

  // Optimistic render — mark as agent message so it shows agent badge immediately
  // Use the real logged-in agent's name (persisted at login) instead of "You",
  // so it matches what's stored server-side and what the customer sees attributed.
  const _myAgentName = localStorage.getItem('wazibot_username') || 'Agent';
  const _optimisticEl = appendBubble({
    id: null,
    text,
    direction:   'outgoing',
    sender_type: 'agent',     // human agent is typing this
    sender_name: _myAgentName,
    status: 'sent',
    created_at: new Date().toISOString(),
  });
  // Remember this bubble so the realtime echo of this same send can
  // patch it in place instead of rendering as a duplicate message.
  _lastOptimisticMsg = { text, ts: Date.now(), el: _optimisticEl };
  scrollToBottomAndClearIndicator();
  showTyping(900);
  const _sentTo = currentCustomerId;

  try {
    const res = await apiFetch('/chat/send', {
      method: 'POST',
      body: JSON.stringify({ customer_id: _sentTo, text }),
    });
    if (res && res.whatsapp_result && res.whatsapp_result.error) {
      showToast('⚠ Saved but WhatsApp delivery may have failed', true);
    }
  } catch (e) {
    showToast('Send failed: ' + e.message, true);
    // A message id means the realtime echo arrived, so the server did save it.
    if (!_optimisticEl?.dataset.msgId) {
      _optimisticEl?.remove();
      _lastOptimisticMsg = null;
      if (currentCustomerId === _sentTo && !input.value) { input.value = text; autoResize(input); }
    }
  } finally {
    if (sendBtn) sendBtn.disabled = false;
    if (input) input.focus();
  }
}

function handleSendKey(e) {
  if (!e) return;
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendMessage().catch(() => {});
  }
}

function autoResize(el) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 120) + 'px';
}

/* ── READ TRACKING ──────────────────────────────────────── */
async function markRead() {
  if (!currentCustomerId) return;
  // A support session only looks: opening a chat must not mark it read for the owner.
  try { if (sessionStorage.getItem('wazi_impersonating')) return; } catch (_) {}
  try {
    await apiFetch(`/chat/read/${currentCustomerId}`, { method: 'POST' });
    const conv = allConversations.find(c => c.customer_id === currentCustomerId);
    if (conv) {
      conv.unread_count = 0;
      renderContacts(allConversations);
    }
  } catch (_) { /* silent — read tracking is non-critical */ }
}

/* ── TYPING INDICATOR ───────────────────────────────────── */
function showTyping(ms) {
  const el = document.getElementById('typing-indicator');
  if (!el) return;
  el.classList.add('visible');
  scrollToBottom();
  setTimeout(() => { if (el) el.classList.remove('visible'); }, ms);
}

/* ── SCROLL ─────────────────────────────────────────────── */
function scrollToBottom() {
  const c = document.getElementById('chat-messages');
  if (!c) return;
  requestAnimationFrame(() => { if (c) c.scrollTop = c.scrollHeight; });
}

// "Near the bottom" = within `threshold`px of the true bottom. Used to
// decide whether a newly-arrived message should auto-scroll the view
// (user is already following along) or leave the user's position alone
// and surface the "↓ N new messages" indicator instead (user scrolled
// up on purpose to read older messages).
function _isNearBottom(el, threshold = 120) {
  if (!el) return true;
  return (el.scrollHeight - el.scrollTop - el.clientHeight) < threshold;
}

let _pendingNewMsgCount = 0;

function _showNewMessageIndicator(count) {
  const el = document.getElementById('new-msg-indicator');
  if (!el) return;
  el.textContent = `↓ ${count} new message${count === 1 ? '' : 's'}`;
  el.style.display = 'flex';
}

function _hideNewMessageIndicator() {
  _pendingNewMsgCount = 0;
  const el = document.getElementById('new-msg-indicator');
  if (el) el.style.display = 'none';
}

function scrollToBottomAndClearIndicator() {
  scrollToBottom();
  _hideNewMessageIndicator();
}

// Once the user scrolls down to the bottom themselves (without clicking
// the indicator), the indicator has served its purpose — clear it rather
// than leaving a stale "↓ 3 new messages" pill sitting over content
// they've already seen.
let _scrollListenerAttached = false;
function _attachScrollListener() {
  if (_scrollListenerAttached) return;
  const c = document.getElementById('chat-messages');
  if (!c) return;
  c.addEventListener('scroll', () => {
    if (_pendingNewMsgCount > 0 && _isNearBottom(c)) {
      _hideNewMessageIndicator();
    }
  });
  _scrollListenerAttached = true;
}

/* ── OPTIMISTIC-SEND / REALTIME-ECHO RECONCILIATION ────────
   sendMessage() below renders the agent's own outgoint message
   immediately (before the server confirms it), so the UI feels instant.
   When the realtime event for that same message arrives moments later
   it must not render as a second, duplicate bubble. Rather than
   dedupe-by-text broadly (two genuinely identical messages can happen
   legitimately), this narrowly matches the single most recent
   optimistic bubble against the realtime echo — same direction, same
   sender, same text, arriving within a few seconds — and patches its
   id/status in place instead of appending a new bubble. */
let _lastOptimisticMsg = null; // { text, ts, el }

function _reconcileOptimisticBubble(message) {
  if (!_lastOptimisticMsg) return false;
  if (message.direction !== 'outgoing') return false;
  if ((message.text || '') !== _lastOptimisticMsg.text) return false;
  if (Date.now() - _lastOptimisticMsg.ts > 15000) return false;

  const el = _lastOptimisticMsg.el;
  _lastOptimisticMsg = null;
  if (!el || !el.isConnected) return false;

  if (message.id != null) el.dataset.msgId = String(message.id);
  const statusEl = el.querySelector('.msg-status');
  if (statusEl && message.status) {
    statusEl.className = 'msg-status ' + message.status;
  }
  return true;
}

/* ── UTILS ──────────────────────────────────────────────── */
function safeText(val) {
  if (val === null || val === undefined) return '';
  return String(val);
}

// Non-text WhatsApp messages are stored as a fixed placeholder token
// (see backend/routes/webhook_routes.py) rather than real text — the
// conversation-row preview showed that raw token verbatim ("[image]",
// "[voice_note]", …) instead of a readable label. Maps only the exact
// tokens the backend actually writes; anything else (including a
// genuine customer message that happens to contain brackets) passes
// through unchanged rather than being reinterpreted.
const _MEDIA_PREVIEW_LABELS = {
  '[image]':        '📷 Image',
  '[video]':        '🎥 Video',
  '[voice_note]':   '🎤 Voice message',
  '[location]':     '📍 Location',
  '[contact_card]': '👤 Contact',
};

function formatMessagePreview(text) {
  const t = safeText(text);
  return _MEDIA_PREVIEW_LABELS[t] || t;
}

function escHtml(s) {
  return safeText(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
// Safe JS string-literal argument for a double-quoted inline handler attribute
// (escHtml alone leaves ' and \ live inside a JS string): onclick="fn(${jsArg(v)})"
function jsArg(s) {
  return escHtml(JSON.stringify(String(s == null ? '' : s)).replace(/</g, '\\u003c').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029'));
}

function formatTime(iso) {
  if (!iso) return '—';
  try {
    let s = String(iso).trim().replace(' ', 'T');
    if (!/[Z+][0-9]*$/.test(s.slice(10))) s += 'Z';
    const d = new Date(s);
    if (isNaN(d.getTime())) return '—';
    const now  = new Date();
    const diff = now - d;
    if (diff < 0)       return d.toLocaleString();
    if (diff < 60000)   return 'just now';
    if (diff < 3600000) return Math.floor(diff / 60000) + 'm ago';
    if (diff < 86400000) return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
    return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short' });
  } catch { return '—'; }
}

// ── U2b accessibility helpers (additive; markup/keyboard behaviour only) ──
// 1) ONE delegated keydown: Enter/Space on role="button" / [data-kbd-click]
//    elements that are not native controls triggers click().
// 2) ONE shared dialog helper: remember/restore focus, move focus in on open,
//    Escape closes via the dialog's existing close function, Tab is trapped
//    inside aria-modal dialogs. Dialogs keep showing/hiding exactly as before;
//    open/close is detected from their existing class/style change.
const _A11Y_FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]):not([type="hidden"]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
const _A11Y_DIALOG_CLOSERS = { 'close-conv-modal': 'closeCloseConversationModal' };
const _a11yDialogStack = [];

function _a11yIsNative(el) {
  const t = String((el && el.tagName) || '').toLowerCase();
  return t === 'button' || t === 'a' || t === 'input' || t === 'select' || t === 'textarea' || t === 'summary';
}

function _a11yKbdClick(e) {
  if (e.key !== 'Enter' && e.key !== ' ' && e.key !== 'Spacebar') return false;
  if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return false;
  const t = e.target;
  if (!t || typeof t.matches !== 'function' || !t.matches('[role="button"],[data-kbd-click]')) return false;
  if (_a11yIsNative(t) || t.isContentEditable) return false;
  e.preventDefault(); // stops Space from scrolling the page
  t.click();
  return true;
}

function _a11yFocusables(root) {
  return Array.from(root.querySelectorAll(_A11Y_FOCUSABLE))
    .filter(el => !el.disabled && !el.hidden && (typeof el.getClientRects !== 'function' || el.getClientRects().length > 0));
}

function _a11yTrapTab(e, root) {
  if (!root || e.key !== 'Tab') return false;
  const f = _a11yFocusables(root);
  if (!f.length) { e.preventDefault(); if (typeof root.focus === 'function') root.focus(); return true; }
  const first = f[0], last = f[f.length - 1], a = document.activeElement;
  const outside = !root.contains(a);
  if (e.shiftKey && (a === first || a === root || outside)) { e.preventDefault(); last.focus(); return true; }
  if (!e.shiftKey && (a === last || outside)) { e.preventDefault(); first.focus(); return true; }
  return false;
}

function _a11yIsDialogOpen(el) {
  return !!(el && ((el.classList && el.classList.contains('open')) || (el.style && el.style.display && el.style.display !== 'none')));
}

function _a11yDialogOpened(el) {
  if (!el || _a11yDialogStack.some(d => d.el === el)) return;
  _a11yDialogStack.push({ el, prev: document.activeElement });
  // Skip when the existing open helper already moved focus into the dialog.
  if (el.contains(document.activeElement)) return;
  const f = _a11yFocusables(el);
  if (f.length) f[0].focus();
  else { if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1'); el.focus(); }
}

function _a11yDialogClosed(el) {
  const i = _a11yDialogStack.findIndex(d => d.el === el);
  if (i < 0) return;
  const prev = _a11yDialogStack.splice(i, 1)[0].prev;
  const a = document.activeElement;
  const lost = !a || a === document.body || el.contains(a);
  if (lost && prev && prev !== document.body && typeof prev.focus === 'function' && document.contains(prev)) prev.focus();
}

function _a11yTopDialog() {
  for (let i = _a11yDialogStack.length - 1; i >= 0; i--) {
    if (_a11yIsDialogOpen(_a11yDialogStack[i].el)) return _a11yDialogStack[i].el;
  }
  return null;
}

function _a11yEscape(e) {
  if (e.key !== 'Escape' || e.defaultPrevented) return false;
  const el = _a11yTopDialog();
  const fn = el && _A11Y_DIALOG_CLOSERS[el.id];
  if (fn && typeof window[fn] === 'function') { window[fn](); return true; }
  if (el && el.hasAttribute('data-a11y-esc-hide')) { el.style.display = 'none'; return true; }
  return false;
}

document.addEventListener('keydown', e => {
  if (_a11yKbdClick(e)) return;
  if (_a11yEscape(e)) return;
  const top = _a11yTopDialog();
  if (top && top.getAttribute('aria-modal') === 'true') _a11yTrapTab(e, top);
});

if (typeof MutationObserver !== 'undefined') {
  const _a11yState = new WeakMap();
  new MutationObserver(recs => {
    const seen = new Set();
    recs.forEach(r => {
      const el = r.target;
      if (seen.has(el) || !el.getAttribute || el.getAttribute('role') !== 'dialog' || el.hasAttribute('data-a11y-self')) return;
      seen.add(el);
      const now = _a11yIsDialogOpen(el);
      if (!!_a11yState.get(el) === now) return;
      _a11yState.set(el, now);
      if (now) _a11yDialogOpened(el); else _a11yDialogClosed(el);
    });
  }).observe(document.documentElement, { attributes: true, subtree: true, attributeFilter: ['class', 'style'] });
}
// ── U2b end ──

/* ── TOAST ──────────────────────────────────────────────── */
let toastTimer;

function showToast(msg, isError = false) {
  let t = document.getElementById('toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'toast';
    t.className = 'toast hidden';
    t.setAttribute('aria-atomic', 'true');
    document.body.appendChild(t);
  }
  t.setAttribute('role', isError ? 'alert' : 'status'); t.setAttribute('aria-live', isError ? 'assertive' : 'polite');
  t.textContent = msg;
  t.style.borderLeftColor = isError ? 'var(--red)' : 'var(--green)';
  t.style.color = isError ? 'var(--red)' : 'var(--green)';
  t.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { if (t) t.classList.add('hidden'); }, 3200);
}

/* ── INIT ───────────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  initTheme();

  // Theme toggle button
  const themeBtn = document.getElementById('theme-toggle');
  if (themeBtn) themeBtn.addEventListener('click', toggleTheme);

  // Hamburger
  const hamburger = document.getElementById('hamburger');
  if (hamburger) hamburger.addEventListener('click', toggleSidebar);

  // Sidebar overlay click-to-close
  const overlay = document.getElementById('sidebar-overlay');
  if (overlay) overlay.addEventListener('click', closeSidebar);

  // Close sidebar on escape key
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && sidebarOpen) closeSidebar();
  });

  // WS
  try { connectWS(); } catch (e) { console.warn('WS init failed:', e); }

  // Initial load
  loadConversations(true)
    .then(() => openChatFromQueryParam())
    .catch(e => console.warn('Initial load failed:', e));

  // Fallback poll every 30s: skipped while the tab is hidden or the live socket is healthy; one
  // refresh when the tab becomes visible again (and the socket is brought back if it dropped).
  setInterval(() => {
    if (document.hidden || !token) return;
    if (wsConn && wsConn.readyState === WebSocket.OPEN) return;
    loadConversations(false).catch(() => {});
  }, 30000);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden || !token) return;
    loadConversations(false).catch(() => {});
    if (!_wsStopped && (!wsConn || wsConn.readyState === WebSocket.CLOSED)) { clearTimeout(_wsTimer); _wsTimer = null; connectWS(); }
  });
});

/* ── DEEP LINK: /inbox?phone=+263... opens that customer's chat ──
   Used by the CRM "Open Chat" action (dashboard.js openInboxForDrawer())
   so it lands on the right conversation instead of just the inbox home. */
function openChatFromQueryParam() {
  try {
    const params = new URLSearchParams(window.location.search);
    const phone = (params.get('phone') || '').trim();
    if (!phone) return;
    const match = allConversations.find(c => c.phone === phone);
    if (match) {
      openChat(match.customer_id, match.phone, match.last_seen);
    } else {
      showToast(`No conversation found yet for ${phone}`);
    }
  } catch (e) { /* non-fatal — deep link is a convenience, not required */ }
}


/* ══════════════════════════════════════════════════════════
   CLEAR INBOX — clear read chats or all chats
══════════════════════════════════════════════════════════ */

async function clearReadChats() {
  // Find all conversations with unread_count === 0 and delete them
  const readConvos = allConversations.filter(c => (c.unread_count || 0) === 0);
  if (!readConvos.length) {
    showToast('No read conversations to clear.');
    return;
  }
  if (!confirm(`Clear ${readConvos.length} read conversation${readConvos.length !== 1 ? 's' : ''}? Messages will be removed from the inbox.`)) return;

  const done = new Set();
  for (const c of readConvos) {
    try {
      await apiFetch(`/chat/conversations/${c.customer_id}`, { method: 'DELETE' });
      done.add(c.customer_id);
    } catch (_) {}
  }

  const cleared = done.size, failed = readConvos.length - cleared;
  allConversations = allConversations.filter(c => !done.has(c.customer_id));
  renderContacts(allConversations);
  showToast(`🗑 Cleared ${cleared} read conversation${cleared !== 1 ? 's' : ''}` + (failed ? `. ${failed} could not be cleared.` : ''), failed > 0);

  // If the open chat was one of the cleared ones, close it
  const openStillExists = allConversations.some(c => c.customer_id === currentCustomerId);
  if (!openStillExists) {
    currentCustomerId = null;
    currentPhone      = null;
    const noSel = document.getElementById('no-selection');
    const ac    = document.getElementById('active-chat');
    if (noSel) noSel.style.display = 'flex';
    if (ac)    ac.style.display    = 'none';
  }
}

async function confirmClearAll() {
  const total = allConversations.length;
  if (!total) {
    showToast('Inbox is already empty.');
    return;
  }
  if (!confirm(`Clear ALL ${total} conversations?

This removes all message history from the inbox. Customer and order records are kept.

This cannot be undone.`)) return;

  const done = new Set();
  for (const c of allConversations) {
    try {
      await apiFetch(`/chat/conversations/${c.customer_id}`, { method: 'DELETE' });
      done.add(c.customer_id);
    } catch (_) {}
  }

  const cleared = done.size;
  allConversations = allConversations.filter(c => !done.has(c.customer_id));
  const failed = allConversations.length;
  renderContacts(allConversations);
  if (!allConversations.some(c => c.customer_id === currentCustomerId)) {
    currentCustomerId = null;
    currentPhone      = null;
    const noSel = document.getElementById('no-selection');
    const ac    = document.getElementById('active-chat');
    if (noSel) noSel.style.display = 'flex';
    if (ac)    ac.style.display    = 'none';
  }

  showToast(`🗑 Cleared ${cleared} conversation${cleared !== 1 ? 's' : ''}` + (failed ? `. ${failed} could not be cleared.` : ''), failed > 0);
}


/* ══════════════════════════════════════════════════════════
   QUICK ACTIONS BAR — Phase 2
   Show / hide when a conversation is opened.
   All functions use existing apiFetch() and showToast().
══════════════════════════════════════════════════════════ */

function showQuickActions() {
  const bar = document.getElementById('quick-actions-bar');
  if (bar) bar.style.display = 'flex';
}

function hideQuickActions() {
  const bar = document.getElementById('quick-actions-bar');
  if (bar) bar.style.display = 'none';
}

// Hook into existing openChat — show bar when a chat opens
const _origOpenChat = typeof openChat === 'function' ? openChat : null;
// We patch via a wrapper so existing openChat logic is unchanged
(function() {
  const _orig = window.openChat;
  window.openChat = async function(customerId, phone, lastSeen) {
    await _orig.call(this, customerId, phone, lastSeen);
    showQuickActions();
    checkPaymentVerification(phone);
  };
})();

/* ── Payment proof verification banner ──────────────────────
   Surfaces "customer submitted a transaction ID / screenshot, go verify
   it" separately from the normal quick-actions bar — this needs to stay
   visible and actionable even though regular send-actions are gated
   behind human handoff (see updateHandoffUI's data-requires-handoff
   gating above), since the team needs to notice and act on a submitted
   proof whether or not they've already taken manual control of the chat. */
async function checkPaymentVerification(phone) {
  const banner = document.getElementById('payment-verify-banner');
  if (!banner) return;
  banner.style.display = 'none';
  if (!phone) return;

  const orders = await _findCustomerOrders(phone);
  const order  = orders.find(o => PAYMENT_VERIFICATION_STATUSES.includes(o.payment_status));
  if (!order) return;

  const method = (order.payment_method || 'payment').replace(/_/g,' ').replace(/\b\w/g, c => c.toUpperCase());
  const proof  = (order.payment_reference || '').split('|').slice(1).join('|').trim(); // "ORDER-44 | Txn/Proof: ..." → the proof part
  banner.innerHTML = `
    <span>🔍 <strong>ORDER-${escHtml(order.id)}</strong> — ${escHtml(method)} payment proof submitted${proof ? `: <em>${escHtml(proof)}</em>` : ' (image)'}. Please verify before confirming.</span>
    <button class="btn btn-ghost" style="font-size:11px;padding:4px 10px;white-space:nowrap;" onclick="verifyAndMarkPaid()">✅ Verify &amp; Mark Paid</button>
  `;
  banner.dataset.orderId = order.id;
  banner.style.display = 'flex';
}

// Verifying proof is a judgment call a human has to make (checking the
// screenshot/txn ID actually matches), so — consistent with Mark Paid /
// Request Payment elsewhere in this bar — it only proceeds once the chat
// is in human-agent mode. Unlike those buttons, this one is allowed to
// switch handoff on itself rather than just staying disabled, since the
// whole point of this banner is "come look at this now".
async function verifyAndMarkPaid() {
  if (!currentCustomerId) return;
  if (!currentHandoffState) {
    try {
      await apiFetch(`/chat/handoff/${currentCustomerId}/request`, { method: 'POST' });
      currentHandoffState = true;
      updateHandoffUI(true);
      loadConversations(false).catch(() => {});
    } catch (e) {
      showToast('⚠ Could not switch to Agent mode: ' + e.message, true);
      return;
    }
  }
  await qaMarkPaid();
  checkPaymentVerification(currentPhone);
}

// ── Quick action handlers ───────────────────────────────────────────

// Bug fix: these three actions used to look a customer's order up via
// /payments/reminders/pending, which only returns orders that are already
// stale (1h+ old — see workflows/payment_reminder.py's FIRST_REMINDER_HOURS).
// That's the right source for the automated "Reminders" nudge queue, but
// it meant Request Payment / Mark Paid / Invoice silently found nothing for
// any order placed within the last hour — even though the Overview's
// "Needs Attention" panel (loadNeedsAttention() in dashboard.js) flags
// those same orders immediately, by reading ALL orders. Pressing "Request
// Payment" would then show the Overview notification but the button
// itself (and Orders/pending-payments) found nothing to act on. Fixed by
// reading the same full order list the Needs Attention panel and Orders
// page already use (GET /orders), so all three agree regardless of how
// old the order is.
//
// Also note: payment state lives in payment_status, not status — status
// is the fulfillment-lifecycle column (pending/confirmed/preparing/…) and
// only happens to read "pending_cash" for cash orders specifically; an
// EcoCash/PayPal/BLIK order awaiting payment stays status="pending" the
// whole time. payment_status is the column crud.update_order_payment()
// (the actual checkout code) writes to, so it's the one source of truth
// used here — matching the same fix applied to loadNeedsAttention().
const PAYMENT_PENDING_STATUSES = ['awaiting_payment', 'payment_review', 'pending_cash'];

// Proof-of-payment verification (EcoCash / PayPal manual review).
// services/ai.py sets payment_status="awaiting_confirmation" the moment a
// customer submits a transaction ID or screenshot while in the
// awaiting_proof conversation state (see P1 — AWAITING PROOF STATE). Until
// now nothing surfaced that anywhere for the business: it wasn't in
// PAYMENT_PENDING_STATUSES above (so Needs Attention / Reminders / Mark
// Paid never looked for it), and the conversation-summary "pending
// payment" chip gets cleared the moment proof comes in (state moves on to
// awaiting_fulfillment/awaiting_address). A submitted proof could sit
// forever with no one told to go check it. checkPaymentVerification()
// below surfaces it as its own banner in the open chat.
const PAYMENT_VERIFICATION_STATUSES = ['awaiting_confirmation'];

async function _findCustomerOrders(phone) {
  try {
    const raw = await apiFetch('/orders');
    const orders = Array.isArray(raw) ? raw : (raw && raw.data ? raw.data : []);
    // /orders is already sorted newest-first (crud.get_orders orders by id desc)
    return orders.filter(o => o.customer_phone === phone);
  } catch (_) {
    return [];
  }
}

async function qaRepeatLastOrder() {
  if (!currentCustomerId) return;
  const msg = "🔄 *Repeating your last order*\n\nJust reply *yes* to confirm and I'll add it to your cart!";
  await _qaSend(msg, 'Repeat order message sent ✓');
}

async function qaRequestPayment() {
  if (!currentCustomerId || !currentPhone) return;

  // Try to find an unpaid order for this customer
  let paymentMsg = "💳 *Payment Reminder*\n\nYou have a pending payment. Please complete your payment to confirm your order.\n\nType *help* if you need the payment details again.";

  const orders = await _findCustomerOrders(currentPhone);
  const match  = orders.find(o => PAYMENT_PENDING_STATUSES.includes(o.payment_status));
  if (match) {
    const ref   = `ORDER-${match.id}`;
    const total = parseFloat(match.total_price || 0).toFixed(2);
    const method = (match.payment_method || 'Payment').replace(/_/g,' ').replace(/\b\w/g, c => c.toUpperCase());
    paymentMsg = `💳 *Payment Due*\n\n📦 Order: *${ref}*\n💰 Amount: *$${total}*\n📱 Method: *${method}*\n\nPlease complete your payment to confirm your order. Reply *paid* once done.`;
  }

  await _qaSend(paymentMsg, 'Payment request sent ✓');
}

async function qaMarkPaid() {
  if (!currentCustomerId || !currentPhone) return;

  // Matches either "still owes money" (PAYMENT_PENDING_STATUSES) or
  // "submitted proof, needs verifying" (PAYMENT_VERIFICATION_STATUSES) —
  // Mark Paid is the same confirm action either way, the only difference
  // is whether a human needs to eyeball a screenshot first.
  const orders = (await _findCustomerOrders(currentPhone))
    .filter(o => PAYMENT_PENDING_STATUSES.includes(o.payment_status)
              || PAYMENT_VERIFICATION_STATUSES.includes(o.payment_status));

  if (!orders.length) {
    showToast('ℹ No pending-payment orders found for this customer');
    return;
  }

  const order = orders[0];
  if (!confirm(`Mark ORDER-${order.id} (${order.currency_symbol || '$'}${parseFloat(order.total_price||0).toFixed(2)}) as PAID?`)) return;

  try {
    // Marking paid only ever confirms — it must never also fire a "please
    // pay" reminder nudge at the customer in the same action (that was a
    // real bug here: a reminder nudge used to be sent right before the
    // confirm call, so a customer could get "please pay" immediately
    // followed by "payment confirmed" for the same order).
    await apiFetch(`/payments/manual/confirm`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ order_id: order.id, reference: `ORDER-${order.id}`, amount: parseFloat(order.total_price || 0) }),
    });
    showToast(`✅ ORDER-${order.id} marked as paid`);
    checkPaymentVerification(currentPhone);
  } catch (e) {
    showToast('⚠ Could not mark paid: ' + e.message, true);
  }
}

async function qaCreateDelivery() {
  if (!currentCustomerId) return;
  const msg = "🚚 *Delivery Confirmation*\n\nPlease send your *full delivery address* (street, suburb, city) and we'll arrange delivery for your order.";
  await _qaSend(msg, 'Delivery request sent ✓');
}

async function qaViewOrders() {
  if (!currentPhone) return;
  // Open the dashboard's Orders section filtered to this phone in a new tab.
  // (Previously used a #orders?phone= hash the dashboard never read, so this
  // silently did nothing beyond opening the dashboard home — dashboard.js
  // now reads ?openOrdersFor= on load and pre-fills the Orders search box.)
  const dashUrl = `/dashboard?openOrdersFor=${encodeURIComponent(currentPhone)}`;
  window.open(dashUrl, '_blank');
}

// UI/UX audit (Phase 7): Live Inbox could jump to a customer's Orders but
// not their full CRM record (segment, spend, name-edit) — same gap Phase 6
// closed for the Conversations tab. Reuses the dashboard's CRM drawer via
// the same ?openXFor= deep-link pattern qaViewOrders() already established.
async function qaViewCustomer() {
  if (!currentPhone) return;
  const dashUrl = `/dashboard?openCrmFor=${encodeURIComponent(currentPhone)}`;
  window.open(dashUrl, '_blank');
}

async function qaGenerateInvoice() {
  if (!currentCustomerId || !currentPhone) return;

  // Find the most recent order for this customer, any status — an invoice
  // is just as valid for a confirmed/paid order as a pending one, so this
  // (unlike Request Payment / Mark Paid) intentionally does NOT filter to
  // payment-pending statuses.
  let invoiceSent = false;
  const orders = await _findCustomerOrders(currentPhone);
  if (orders.length > 0) {
    const orderId = orders[0].id;
    const invoiceUrl = `${window.location.origin}/invoice/${orderId}`;
    const msg = `🧾 *Invoice for ORDER-${orderId}*\n\nYou can download your invoice here:\n${invoiceUrl}`;
    await _qaSend(msg, `Invoice link sent for ORDER-${orderId} ✓`);
    invoiceSent = true;
  }

  if (!invoiceSent) {
    showToast('ℹ No recent orders found for this customer');
  }
}

// ── Internal sender ───────────────────────────────────────

async function _qaSend(text, successMsg) {
  if (!currentCustomerId || !text) return;
  try {
    const allBtns = document.querySelectorAll('.qa-btn');
    allBtns.forEach(b => { b.disabled = true; });

    await apiFetch('/chat/send', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ customer_id: currentCustomerId, text }),
    });

    // Reload messages to show what was sent
    await loadMessages(currentCustomerId, true);
    showToast(successMsg || 'Sent ✓');
  } catch (e) {
    showToast('⚠ Send failed: ' + e.message, true);
  } finally {
    const allBtns = document.querySelectorAll('.qa-btn');
    allBtns.forEach(b => { b.disabled = false; });
  }
}


/* ══════════════════════════════════════════════════════════
   UX ENHANCEMENTS — Phases 1-7
   All additive. Existing functions unchanged.
══════════════════════════════════════════════════════════ */

/* ── Phase 1: Handoff reason & conversation summary ── */

const HANDOFF_REASONS = [
  'Payment Issue', 'Refund Request', 'Delivery Problem',
  'Complaint', 'Complex Order', 'Product Question', 'Technical Issue', 'Other'
];
// UI/UX audit (Phase 8): labels/values kept separate so the chip can show
// a friendly label while still sending the exact 'urgent'/'normal'/'low'
// strings the backend (handoff_priority) and the Dashboard queue badges
// already expect (dashboard.js's prioStyle/prioLabel switch on these exact
// values — see loadHandoffStats).
const HANDOFF_PRIORITIES = [
  { value: 'urgent', label: '🔴 Urgent' },
  { value: 'normal', label: '🔵 Normal' },
  { value: 'low',    label: '⚪ Low' },
];
let _selectedReason = 'Other';
let _handoffPriority = 'normal';

function openHandoffReasonModal() {
  const modal = document.getElementById('handoff-reason-modal');
  const grid  = document.getElementById('reason-chips');
  const prioGrid = document.getElementById('priority-chips');
  if (!modal || !grid) return;

  grid.innerHTML = HANDOFF_REASONS.map(r =>
    `<div class="reason-chip ${r === _selectedReason ? 'selected' : ''}" role="button" tabindex="0"
          onclick="selectReason(${jsArg(r)})">${escHtml(r)}</div>`
  ).join('');

  // Reset to 'normal' each time the modal opens, same as the reason grid
  // resets to its default — a leftover 'urgent' from a previous handoff
  // must never silently carry over to the next one.
  _handoffPriority = 'normal';
  if (prioGrid) {
    prioGrid.innerHTML = HANDOFF_PRIORITIES.map(p =>
      `<div class="reason-chip ${p.value === _handoffPriority ? 'selected' : ''}" role="button" tabindex="0"
            onclick="selectPriority(${jsArg(p.value)})" data-priority="${escHtml(p.value)}">${escHtml(p.label)}</div>`
    ).join('');
  }

  document.getElementById('reason-custom').value = '';
  modal.classList.add('open');
  // UI/UX audit (Phase 11): this modal had no Esc-to-close and no focus
  // management at all — the only other modals/panels in this file that
  // handle Esc are the sidebar and help panel. Moves focus onto the custom-
  // reason field (a safe, always-present focusable element) and restores it
  // to whatever triggered the modal (the "Take Over" handoff button) on close.
  _lastFocusedBeforeHandoffModal = document.activeElement;
  setTimeout(() => document.getElementById('reason-custom')?.focus(), 0);
}

let _lastFocusedBeforeHandoffModal = null;

document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  const modal = document.getElementById('handoff-reason-modal');
  if (modal && modal.classList.contains('open')) closeHandoffReasonModal();
});

function selectPriority(p) {
  _handoffPriority = p;
  document.querySelectorAll('#priority-chips .reason-chip').forEach(c => {
    c.classList.toggle('selected', c.dataset.priority === p);
  });
}

function closeHandoffReasonModal() {
  const modal = document.getElementById('handoff-reason-modal');
  if (modal) modal.classList.remove('open');
  if (_lastFocusedBeforeHandoffModal && typeof _lastFocusedBeforeHandoffModal.focus === 'function') {
    _lastFocusedBeforeHandoffModal.focus();
  }
  _lastFocusedBeforeHandoffModal = null;
}

function selectReason(r) {
  _selectedReason = r;
  // Scoped to #reason-chips only — the priority grid below reuses the same
  // .reason-chip class for visual consistency, and an unscoped selector here
  // would wipe the priority chip's "selected" highlight on every reason pick.
  document.querySelectorAll('#reason-chips .reason-chip').forEach(c => {
    c.classList.toggle('selected', c.textContent === r);
  });
}

async function confirmHandoffWithReason() {
  if (!currentCustomerId) return;
  const custom = (document.getElementById('reason-custom')?.value || '').trim();
  const reason = custom || _selectedReason;
  closeHandoffReasonModal();

  try {
    await apiFetch(`/chat/handoff/${currentCustomerId}/request-with-reason`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ reason, priority: _handoffPriority }),
    });
    currentHandoffState = true;
    _handoffMeta[currentCustomerId] = { reason, priority: _handoffPriority };
    updateHandoffUI(true);
    showToast(`👤 Agent mode — ${reason}`);
    await loadConvSummary(currentCustomerId);
  } catch (e) {
    showToast('⚠ Handoff failed: ' + e.message, true);
  }
}

// Patch existing toggleHandoff to open reason modal when pausing
(function() {
  const _orig = window.toggleHandoff;
  window.toggleHandoff = async function() {
    if (!currentHandoffState) {
      // Opening handoff — show reason modal
      openHandoffReasonModal();
    } else {
      // Releasing handoff — use existing logic
      await _orig.call(this);
    }
  };
})();

// U5: "Return to AI" undo — wraps the toggle; same endpoints as the original flow.
(function() {
  const _prev = window.toggleHandoff;
  let undoTimer = null;
  function hideUndo() {
    clearTimeout(undoTimer);
    const t = document.getElementById('undo-toast');
    if (t) t.remove();
  }
  function showUndo(cid, meta) {
    hideUndo();
    const base = document.getElementById('toast');
    if (base) base.classList.add('hidden');
    const t = document.createElement('div');
    t.id = 'undo-toast';
    t.className = 'toast toast-undo';
    t.setAttribute('role', 'status'); t.setAttribute('aria-live', 'polite'); t.setAttribute('aria-atomic', 'true');
    const span = document.createElement('span');
    span.textContent = 'AI mode resumed';
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'toast-undo-btn'; b.textContent = 'Undo';
    b.onclick = async () => {
      b.disabled = true;
      try {
        if (meta && meta.reason) {
          await apiFetch(`/chat/handoff/${cid}/request-with-reason`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: meta.reason, priority: meta.priority || 'normal' }),
          });
        } else {
          await apiFetch(`/chat/handoff/${cid}/request`, { method: 'POST' });
        }
        hideUndo();
        if (cid === currentCustomerId) { currentHandoffState = true; updateHandoffUI(true); }
        showToast('👤 Agent mode restored — AI paused.');
        loadConversations(false).catch(() => {});
      } catch (e) {
        hideUndo();
        showToast('Undo failed: ' + e.message, true);
      }
    };
    t.appendChild(span); t.appendChild(b);
    document.body.appendChild(t);
    undoTimer = setTimeout(hideUndo, 8000);
  }
  window.toggleHandoff = async function() {
    const cid = currentCustomerId, was = currentHandoffState;
    const meta = cid ? Object.assign({}, _handoffMeta[cid] || {}) : null;
    await _prev.apply(this, arguments);
    if (cid && was && !currentHandoffState) showUndo(cid, meta);
  };
})();

// Conversation summary
async function loadConvSummary(customerId) {
  const panel = document.getElementById('conv-summary-panel');
  if (!panel) return;
  if (!customerId) { panel.classList.remove('visible'); return; }

  try {
    const data = await apiFetch(`/chat/handoff/${customerId}/summary`);
    if (data && data.handoff_reason) _handoffMeta[customerId] = { reason: data.handoff_reason, priority: data.handoff_priority || 'normal' };
    const chips = [
      data.segment === 'vip'   ? `<span class="conv-summary-chip vip">⭐ VIP</span>` :
      data.segment === 'loyal' ? `<span class="conv-summary-chip loyal">💚 Loyal</span>` : '',
      data.order_count > 0 ? `<span class="conv-summary-chip">🛒 ${data.order_count} orders</span>` : '',
      data.total_spent > 0 ? `<span class="conv-summary-chip">💰 $${parseFloat(data.total_spent).toFixed(2)}</span>` : '',
      data.handoff_reason ? `<span class="conv-summary-chip urgent">📌 ${escHtml(data.handoff_reason)}</span>` : '',
      data.pending_payment ? `<span class="conv-summary-chip urgent">💳 ${escHtml(data.pending_payment)}</span>` : '',
    ].filter(Boolean).join('');

    // Phase 9: internal AI handoff summary (CUSTOMER/ISSUE/ORDER/PURCHASE/
    // REQUEST/AI SUMMARY) — for the agent only, shown as a small collapsible
    // note below the existing chips. Never sent to the customer.
    const aiSummaryBlock = data.handoff_ai_summary
      ? `<details class="conv-summary-ai-note">
           <summary>🧠 AI handoff summary</summary>
           <pre>${escHtml(data.handoff_ai_summary)}</pre>
         </details>`
      : '';

    panel.innerHTML = (chips || `<span class="conv-summary-chip">New Customer</span>`) + aiSummaryBlock;
    // UI/UX audit: this panel (segment, order count, spend, pending payment)
    // was only ever shown once an agent had taken over via handoff — an
    // agent chatting normally (AI still handling) had no customer context
    // at all. It's useful any time a chat is open, not just during handoff.
    panel.classList.add('visible');

    // Phase 7: the summary had order COUNT and total spend but nothing
    // about the most RECENT order — an agent couldn't tell at a glance
    // whether it's pending, paid, or already delivered. Fetched separately
    // (not blocking the panel above) reusing the same /orders endpoint the
    // Dashboard's CRM/Order drawers already call.
    if (data.order_count > 0) loadConvLastOrderChip(customerId, data.phone);
  } catch (_) {
    panel.classList.remove('visible');
  }
}

async function loadConvLastOrderChip(customerId, phone) {
  const panel = document.getElementById('conv-summary-panel');
  if (!panel || !phone) return;
  try {
    const all = await apiFetch('/orders');
    const orders = (Array.isArray(all) ? all : (all && all.data ? all.data : []))
      .filter(o => o.customer_phone === phone);
    if (!orders.length) return;
    // Panel may have moved on to a different chat while this was in flight.
    if (currentCustomerId !== customerId) return;
    const last = orders.reduce((a, b) => new Date(b.created_at||0) > new Date(a.created_at||0) ? b : a);
    const statusColors = { pending: 'urgent', awaiting_payment: 'urgent', payment_review: 'urgent' };
    const cls = statusColors[last.status] ? 'conv-summary-chip urgent' : 'conv-summary-chip';
    const chip = document.createElement('span');
    chip.className = cls;
    chip.title = 'Most recent order';
    chip.textContent = `📦 #${last.id} · ${(last.status||'pending').replace(/_/g,' ')} · ${formatTime(last.created_at)}`;
    const aiNote = panel.querySelector('.conv-summary-ai-note');
    if (aiNote) panel.insertBefore(chip, aiNote); else panel.appendChild(chip);
  } catch (_) { /* non-critical — panel already shows core context without it */ }
}

// Patch openChat to also load summary
(function() {
  const _orig = window.openChat;
  window.openChat = async function(customerId, phone, lastSeen) {
    await _orig.call(this, customerId, phone, lastSeen);
    await loadConvSummary(customerId);
    await loadAgentNotes(customerId);
    await loadCloseInfo(customerId);
    showQuickActions(); // from Phase 2 quick-actions
  };
})();

// Agent notes
let _agentNotesOpen = false;

function toggleAgentNotes() {
  _agentNotesOpen = !_agentNotesOpen;
  const panel = document.getElementById('agent-notes-panel');
  if (panel) panel.classList.toggle('open', _agentNotesOpen);
}

async function loadAgentNotes(customerId) {
  if (!customerId) return;
  try {
    const data  = await apiFetch(`/chat/handoff/${customerId}/notes`);
    const notes = data.notes || [];
    const list  = document.getElementById('agent-note-list');
    const cnt   = document.getElementById('agent-notes-count');
    if (cnt) cnt.textContent = notes.length ? ` (${notes.length})` : '';
    if (list) {
      list.innerHTML = notes.length
        ? notes.map(n => `
            <div class="agent-note-item">
              ${escHtml(n.text)}
              <div class="agent-note-meta">— ${escHtml(n.agent || 'agent')} · ${escHtml((n.timestamp||'').slice(0,16).replace('T',' '))}</div>
            </div>`).join('')
        : '<div style="color:var(--text-muted);font-size:11px;padding:6px 0;">No notes yet.</div>';
    }
  } catch (_) {}
}

async function saveAgentNote() {
  const input = document.getElementById('agent-note-input');
  const text  = (input?.value || '').trim();
  if (!text || !currentCustomerId) return;
  try {
    await apiFetch(`/chat/handoff/${currentCustomerId}/note?note_text=${encodeURIComponent(text)}`, { method: 'POST' });
    input.value = '';
    await loadAgentNotes(currentCustomerId);
    showToast('Note saved ✓');
  } catch (e) {
    showToast('Failed to save note', true);
  }
}


/* ── Phase 2: Help Panel / Support Assistant ── */

let _helpOpen = false;
const _helpCurrentPage = 'inbox';

function toggleHelp() {
  _helpOpen = !_helpOpen;
  document.getElementById('help-panel')?.classList.toggle('open', _helpOpen);
  if (_helpOpen) setTimeout(() => document.getElementById('help-input')?.focus(), 50);
}
function closeHelp() {
  _helpOpen = false;
  document.getElementById('help-panel')?.classList.remove('open');
}
function askHelpQ(q) {
  const inp = document.getElementById('help-input');
  if (inp) inp.value = q;
  askHelp();
}
async function askHelp() {
  const q = (document.getElementById('help-input')?.value || '').trim();
  if (!q) return;
  const body = document.getElementById('help-body');
  if (!body) return;
  body.innerHTML = '<div style="color:var(--text-dim);font-size:12px;">Looking up…</div>';
  try {
    const data = await apiFetch('/support/ask', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ question: q, context: _helpCurrentPage }),
    });
    let html = `<div class="help-answer">${escHtml(data.answer).replace(/\*(.*?)\*/g, '<strong>$1</strong>')}</div>`;
    if (data.steps?.length) {
      html += `<ol class="help-steps">${data.steps.map(s => `<li>${escHtml(s)}</li>`).join('')}</ol>`;
    }
    if (data.tips?.length) {
      html += data.tips.map(t => `<div class="help-tip">💡 ${escHtml(t)}</div>`).join('');
    }
    if (data.related?.length) {
      html += `<div class="help-related">${data.related.map(r =>
        `<button class="help-related-chip" onclick="askHelpQ(${jsArg('Tell me about ' + r.title)})">${escHtml(r.title)}</button>`
      ).join('')}</div>`;
    }
    body.innerHTML = html;
  } catch (e) {
    body.innerHTML = `<div style="color:var(--red);font-size:12px;">Could not load answer: ${escHtml(e.message)}</div>`;
  }
}

// Close help on Escape
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && _helpOpen) { closeHelp(); return; }
  if ((e.ctrlKey || e.metaKey) && e.key === 'k') { e.preventDefault(); openCmd(); }
});


/* ── Phase 5: Command Palette ── */

const CMD_COMMANDS = [
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-chat"/></svg>', label: 'Open Inbox',         sub: 'View all conversations',    action: () => {} },
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-customers"/></svg>', label: 'View Customers',      sub: 'Browse CRM customer list',  action: () => window.open('/dashboard#customers','_self') },
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-megaphone"/></svg>', label: 'Create Campaign',     sub: 'Send a targeted message',   action: () => window.open('/dashboard#campaigns','_self') },
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-products"/></svg>', label: 'View Orders',         sub: 'See pending and recent orders', action: () => window.open('/dashboard#orders','_self') },
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-overview"/></svg>', label: 'Open Analytics',      sub: 'Revenue and stats',         action: () => window.open('/dashboard#analytics','_self') },
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-clipboard"/></svg>', label: 'View Inventory',      sub: 'Products and stock',        action: () => window.open('/dashboard#inventory','_self') },
  { icon: '⭐', label: 'Show VIP Customers',  sub: 'High-value customer list',  action: () => window.open('/dashboard#customers?segment=vip','_self') },
  { icon: '<svg class="ic ic-red" aria-hidden="true" focusable="false"><use href="#i-dot"/></svg>', label: 'Handoff Queue',       sub: 'Conversations needing agent', action: () => setFilter('handoff') },
  { icon: '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-card"/></svg>', label: 'Pending Payments',    sub: 'Orders awaiting payment',   action: () => window.open('/dashboard#payments','_self') },
  { icon: '💡', label: 'Growth Opportunities', sub: 'Retention and revenue insights', action: () => window.open('/dashboard#overview','_self') },
  { icon: '❓', label: 'Ask for Help',        sub: 'Open the support assistant', action: () => { closeCmd(); toggleHelp(); } },
  { icon: '🔍', label: 'Search Conversations', sub: 'Find a customer',          action: () => document.getElementById('search-input')?.focus() },
];

let _cmdOpen   = false;
let _cmdActive = 0;
let _cmdFiltered = CMD_COMMANDS;

function openCmd() {
  _cmdOpen = true;
  _cmdActive = 0;
  _cmdFiltered = CMD_COMMANDS;
  document.getElementById('cmd-overlay')?.classList.add('open');
  const inp = document.getElementById('cmd-input');
  if (inp) { inp.value = ''; inp.focus(); }
  renderCmdResults();
}
function closeCmd() {
  _cmdOpen = false;
  document.getElementById('cmd-overlay')?.classList.remove('open');
}

function renderCmdResults() {
  const q    = (document.getElementById('cmd-input')?.value || '').toLowerCase();
  _cmdFiltered = q
    ? CMD_COMMANDS.filter(c => c.label.toLowerCase().includes(q) || c.sub.toLowerCase().includes(q))
    : CMD_COMMANDS;

  const box = document.getElementById('cmd-results');
  if (!box) return;

  if (!_cmdFiltered.length) {
    box.innerHTML = `<div style="padding:16px;text-align:center;color:var(--text-dim);font-size:12px;">No results for "${escHtml(q)}"</div>`;
    return;
  }

  box.innerHTML = _cmdFiltered.map((c, i) => `
    <div class="cmd-result ${i === _cmdActive ? 'active' : ''}" role="button" tabindex="0" onclick="execCmd(${i})">
      <span class="cmd-result-icon">${c.icon}</span>
      <div>
        <div class="cmd-result-text">${escHtml(c.label)}</div>
        <div class="cmd-result-sub">${escHtml(c.sub)}</div>
      </div>
    </div>
  `).join('');
}

function execCmd(idx) {
  const cmd = _cmdFiltered[idx];
  if (!cmd) return;
  closeCmd();
  cmd.action();
}

function cmdKeyDown(e) {
  if (e.key === 'Escape')    { closeCmd(); return; }
  if (e.key === 'ArrowDown') { _cmdActive = Math.min(_cmdActive + 1, _cmdFiltered.length - 1); renderCmdResults(); e.preventDefault(); return; }
  if (e.key === 'ArrowUp')   { _cmdActive = Math.max(_cmdActive - 1, 0); renderCmdResults(); e.preventDefault(); return; }
  if (e.key === 'Enter')     { execCmd(_cmdActive); e.preventDefault(); }
}


/* ── #9 CONVERSATION CLOSING ─────────────────────────────────────────────── */

function openCloseConversationModal() {
  if (!currentCustomerId) return;
  const modal = document.getElementById('close-conv-modal');
  if (modal) {
    document.getElementById('close-conv-note').value = '';
    document.getElementById('close-send-msg').checked = true;
    modal.style.display = 'flex';
  }
}

function closeCloseConversationModal() {
  const modal = document.getElementById('close-conv-modal');
  if (modal) modal.style.display = 'none';
}

async function confirmCloseConversation() {
  if (!currentCustomerId) return;
  const note        = (document.getElementById('close-conv-note')?.value || '').trim();
  const sendMsg     = document.getElementById('close-send-msg')?.checked ?? true;
  closeCloseConversationModal();

  try {
    const result = await apiFetch(`/chat/conversations/${currentCustomerId}/close`, {
      method:  'POST',
      body:    JSON.stringify({ note, send_closing_message: sendMsg }),
    });

    if (!result?.ok) throw new Error(result?.detail || 'Close failed');

    showToast('✅ Conversation ended professionally');

    // Show closed badge in chat header
    _showClosedBadge(result.closed_by, result.closed_at);

    // Update conversation in the list — mark as closed
    allConversations = allConversations.map(c =>
      c.customer_id === currentCustomerId
        ? { ...c, _closed: true, _closed_by: result.closed_by, _closed_at: result.closed_at }
        : c
    );
    renderContacts(allConversations);

  } catch (e) {
    showToast('⚠ Could not end conversation: ' + e.message, true);
  }
}

function _showClosedBadge(closedBy, closedAt) {
  // Show a "Closed By: X | At: Y" badge in the chat panel
  const existing = document.getElementById('conv-closed-badge');
  if (existing) existing.remove();

  const convSummary = document.getElementById('conv-summary-panel');
  if (!convSummary) return;

  const badge = document.createElement('div');
  badge.id    = 'conv-closed-badge';
  badge.style.cssText = [
    'display:flex;align-items:center;gap:10px;padding:6px 12px',
    'background:rgba(239,68,68,.08);border:1px solid rgba(239,68,68,.2)',
    'border-radius:8px;font-size:11px;color:var(--text-muted)',
    'margin-top:6px;flex-wrap:wrap;',
  ].join(';');

  const ts = closedAt
    ? new Date(closedAt).toLocaleString('en-GB', {day:'2-digit', month:'short', hour:'2-digit', minute:'2-digit'})
    : '';

  badge.innerHTML = [
    `<span>✖️ <strong>Closed By:</strong> ${escHtml(closedBy || 'Agent')}</span>`,
    ts ? `<span>🕐 <strong>Closed At:</strong> ${ts}</span>` : '',
  ].filter(Boolean).join('<span style="color:var(--border)">|</span>');

  convSummary.after(badge);
}

// Load and show the close badge when opening a chat that was previously closed
async function loadCloseInfo(customerId) {
  try {
    const info = await apiFetch(`/chat/conversations/${customerId}/close-info`);
    if (info?.closed_by && info?.closed_at) {
      _showClosedBadge(info.closed_by, info.closed_at);
    } else {
      // Remove any stale badge
      const existing = document.getElementById('conv-closed-badge');
      if (existing) existing.remove();
    }
  } catch (_) {}
}
