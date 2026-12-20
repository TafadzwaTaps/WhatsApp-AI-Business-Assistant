"""Web defects: blank home, dead palette entries, silent failures, double submits, missing labels."""
import json
import os
import re
import shutil
import subprocess

import pytest

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "static")


def _read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


HTML = _read("dashboard.html")
JS = _read("dashboard.js")
INBOX = _read("inbox.js")
ONBOARDING = _read("onboarding.html")


def _fn(source, name):
    """Source of a top-level function (ends at the first closing brace in column 0)."""
    match = re.search(r"^(?:async )?function %s\(.*?^\}" % name, source, re.M | re.S)
    assert match, name
    return match.group(0)


def _node(tmp_path, script):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    path = tmp_path / "t.js"
    path.write_text(script, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


# ── dashboard ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("role,active,expected", [
    ("business", False, "overview"), ("superadmin", False, "admin-overview"), ("business", True, None),
])
def test_init_opens_home_unless_a_section_is_already_open(tmp_path, role, active, expected):
    block = JS[JS.index("  const _openHome ="):JS.index("  // H4: redirect to Stripe checkout")]
    r = _node(tmp_path, f"""
const calls = [];
const document = {{ querySelector: s => s === '.section.active' ? {json.dumps(active)} || null : null }};
const userRole = {json.dumps(role)};
for (const n of ['loadAdminData','loadOrders','loadProducts','loadConversations','loadCustomerStats','loadNeedsAttention'])
  globalThis[n] = () => calls.push(n);
const showSection = n => calls.push('show:' + n);
{block}
console.log(JSON.stringify(calls));""")
    assert [c[5:] for c in r if c.startswith("show:")] == ([expected] if expected else [])
    if role == "business":
        assert {"loadOrders", "loadProducts", "loadConversations"} <= set(r)


def test_every_literal_section_name_exists():
    names = set(re.findall(r"showSection\('([a-z-]+)'", JS + HTML))
    assert {"products", "crm", "broadcast"} <= names
    assert [n for n in names if f'id="section-{n}"' not in HTML] == []


def test_bookings_error_keeps_the_panel_so_retry_renders(tmp_path):
    r = _node(tmp_path, f"""
const els = {{}};
const wrap = {{ style: {{}}, innerHTML: 'PANEL', parentNode: {{ insertBefore: b => {{ els[b.id] = b; }} }} }};
els['bookings-content'] = wrap;
const document = {{ getElementById: id => els[id] || null, createElement: () => ({{ style: {{}} }}) }};
let _allBookings = [], fail = true;
const apiFetch = async () => {{ if (fail) throw new Error('x'); return {{ bookings: [1] }}; }};
const applyBookingFilters = () => {{}}, loadBookingSettings = () => {{}}, _errorBlock = () => 'RETRY';
{_fn(JS, 'loadBookings')}
{_fn(JS, '_bookingsNotice')}
(async () => {{
  await loadBookings();
  const failed = [wrap.innerHTML, wrap.style.display, els['bookings-notice'].innerHTML];
  fail = false; await loadBookings();
  console.log(JSON.stringify({{ failed, after: [wrap.style.display, els['bookings-notice'].innerHTML] }}));
}})();""")
    assert r["failed"][:2] == ["PANEL", "none"] and "RETRY" in r["failed"][2]
    assert r["after"] == ["", ""]


@pytest.mark.parametrize("status,require,outcome", [
    (403, True, "threw"), (403, False, None), (204, True, None),
])
def test_blocked_write_throws_but_204_does_not(tmp_path, status, require, outcome):
    r = _node(tmp_path, f"""
const API = '', token = 't', _pwSigningOut = false;
const showPlanUpgradeModal = () => {{}};
const fetch = async () => ({{ status: {status}, ok: {json.dumps(status < 400)},
  json: async () => ({{ detail: {{ error: 'plan_required' }} }}), text: async () => '' }});
{_fn(JS, 'apiFetch')}
apiFetch('/bookings/1', {{ method: 'DELETE', _requireSuccess: {json.dumps(require)} }})
  .then(v => console.log(JSON.stringify(v)), () => console.log('"threw"'));""")
    assert r == outcome


@pytest.mark.parametrize("name", ["_bkSetStatus", "_bkCancel", "_bkCancelFromDetail", "submitCreateBooking",
                                  "submitBookingEdit", "nudgeOrder", "sendFromDashboard"])
def test_success_toasting_writes_require_success(name):
    match = re.search(r"async function %s\(" % name, JS)
    if not match:  # the edit handler is found by its endpoint instead
        body = JS[JS.index("// Date/time changed"):JS.index("toast('✅ Booking updated');\n    closeBookingDetailModal")]
    else:
        body = _fn(JS, name)
    assert "_requireSuccess: true" in body


@pytest.mark.parametrize("setup,name,call", [
    ("", "nudgeOrder", "nudgeOrder(1)"),
    ("", "submitCreateBooking", "submitCreateBooking()"),
    ("", "createBusiness", "createBusiness()"),
    ("const _allProducts = [{ id: 1, name: 'A' }];", "duplicateProduct", "duplicateProduct(1)"),
])
def test_double_click_sends_one_request(tmp_path, setup, name, call):
    declaration = re.search(r"^(?:let|const) _\w+ = [^\n]+;\n(?=async function %s\()" % name, JS, re.M).group(0)
    r = _node(tmp_path, f"""
let posts = 0;
const apiFetch = async () => {{ posts++; return {{ ok: true }}; }};
const document = {{ getElementById: () => ({{ value: '1' }}) }};
const ROUTES = {{}}, toast = () => {{}};
const loadReminders = () => {{}}, loadBookings = () => {{}}, loadProducts = () => {{}}, loadAdminData = () => {{}};
const closeModal = () => {{}}, closeCreateBookingModal = () => {{}};
{setup}
{declaration}{_fn(JS, name)}
(async () => {{
  await Promise.all([{call}, {call}]);
  const first = posts;
  await {call};
  console.log(JSON.stringify([first, posts]));
}})();""")
    assert r == [1, 2]


@pytest.mark.parametrize("customers", ["[]", "[{ phone: '+1', id: 1 }]"])
def test_dashboard_reply_text_survives_failure(tmp_path, customers):
    r = _node(tmp_path, f"""
const input = {{ value: 'hello' }}, btn = {{}}, win = {{ dataset: {{ activePhone: '+1' }} }};
const document = {{ getElementById: id => ({{ 'chat-window': win, 'chat-reply-input': input, 'chat-reply-btn': btn }})[id] }};
const autoResizeDashboard = () => {{}}, toast = () => {{}}, loadChatMessages = async () => {{}};
const apiFetch = async p => {{ if (p === '/chat/customers') return {customers}; throw new Error('down'); }};
{_fn(JS, 'sendFromDashboard')}
sendFromDashboard().then(() => console.log(JSON.stringify(input.value)));""")
    assert r == "hello"


# ── live inbox ───────────────────────────────────────────────────────────────
def test_failed_inbox_reply_is_removed_and_restored(tmp_path):
    r = _node(tmp_path, f"""
const input = {{ value: 'hi', style: {{}}, focus() {{}} }}, btn = {{}};
const document = {{ getElementById: id => id === 'send-input' ? input : btn }};
const localStorage = {{ getItem: () => 'A' }};
let currentCustomerId = 1, _lastOptimisticMsg = null, removed = false;
const appendBubble = () => ({{ dataset: {{ msgId: '' }}, remove() {{ removed = true; }} }});
const scrollToBottomAndClearIndicator = () => {{}}, showTyping = () => {{}}, showToast = () => {{}}, autoResize = () => {{}};
const apiFetch = async () => {{ throw new Error('down'); }};
{_fn(INBOX, 'sendMessage')}
sendMessage().then(() => console.log(JSON.stringify([removed, input.value])));""")
    assert r == [True, "hi"]


@pytest.mark.parametrize("name", ["clearReadChats", "confirmClearAll"])
def test_bulk_clear_keeps_and_reports_failures(tmp_path, name):
    r = _node(tmp_path, f"""
let allConversations = [{{ customer_id: 1 }}, {{ customer_id: 2 }}], currentCustomerId = 2, currentPhone = 'p', msg, isErr;
const confirm = () => true, renderContacts = () => {{}};
const showToast = (m, e) => {{ msg = m; isErr = e; }};
const document = {{ getElementById: () => null }};
const apiFetch = async p => {{ if (p.endsWith('/2')) throw new Error('x'); }};
{_fn(INBOX, name)}
{name}().then(() => console.log(JSON.stringify([allConversations.map(c => c.customer_id), currentCustomerId, msg, isErr])));""")
    assert r[:2] == [[2], 2] and "1 could not be cleared" in r[2] and r[3] is True


def test_failed_older_page_keeps_the_chat(tmp_path):
    r = _node(tmp_path, f"""
const box = {{ innerHTML: 'CHAT', scrollHeight: 0, scrollTop: 0 }};
const document = {{ getElementById: () => box }};
let msgOffset = 50, msgLimit = 50, toasted = false;
const showToast = () => {{ toasted = true; }};
const apiFetch = async () => {{ throw new Error('down'); }};
{_fn(INBOX, 'loadMessages')}
loadMessages(1, false).then(() => console.log(JSON.stringify([box.innerHTML, msgOffset, toasted])));""")
    assert r == ["CHAT", 0, True]


# ── onboarding ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("failure", ["http", "network"])
def test_onboarding_lists_what_was_not_saved(tmp_path, failure):
    (tmp_path / "page.html").write_text(ONBOARDING, encoding="utf-8")
    r = _node(tmp_path, f"""
const script = require('fs').readFileSync({json.dumps(str(tmp_path / "page.html"))}, 'utf8')
  .split('<script>').pop().split('</script>')[0];
const els = {{}}, calls = [];
const el = id => els[id] || (els[id] = {{ value: '', textContent: '', innerHTML: '', style: {{}},
  classList: {{ add() {{}}, remove() {{}} }}, addEventListener() {{}} }});
global.document = {{ getElementById: el, querySelectorAll: () => [] }};
global.window = {{ scrollTo() {{}} }};
global.localStorage = {{ getItem: () => 't' }};
global.setTimeout = () => 0;
global.fetch = async path => {{
  calls.push(path);
  if (['/me', '/products', '/me/payment-settings/blik', '/onboarding/step/8'].includes(path)) {{
    if ({json.dumps(failure)} === 'network') throw new Error('offline');
    return {{ ok: false }};
  }}
  return {{ ok: true }};
}};
el('f-connection').value = 'shared'; el('f-prod-name').value = 'Cake'; el('f-blik').value = '1'; el('f-ai-role').value = 'general';
eval(script + `;launch().then(() => console.log(JSON.stringify(
  [el('creds-box').innerHTML, el('success-title').textContent, calls.filter(c => c === '/products').length])))`);""")
    box, title, product_posts = r
    assert "Settings / Products" in box and "first product" in box and "BLIK" in box
    assert "payment settings" in box and "step" not in box
    assert title == "Setup saved" and product_posts == 1


# ── accessible names ─────────────────────────────────────────────────────────
def test_onboarding_controls_are_labelled():
    markup = ONBOARDING.split("<script>")[0]
    ids = re.findall(r'<(?:input|select|textarea)\b[^>]*?\bid="([^"]+)"', markup)
    assert ids and [i for i in ids if f'for="{i}"' not in markup] == []


@pytest.mark.parametrize("ident", [
    "sa-filter-status", "sa-filter-billing", "sa-export-dataset", "prod-filter-cat", "prod-filter-status",
    "prod-sort", "edit-prod-category", "sg-accent-color", "order-drawer-status-select",
])
def test_dashboard_controls_are_named(ident):
    assert re.search(r'id="%s" aria-label="[^"]+"' % ident, HTML)


def test_quick_action_send_reloads_from_the_newest_page():
    """A reload that is not "load more" must reset, or it repeats messages and moves the page offset."""
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[2] / "static" / "inbox.js").read_text(encoding="utf-8")
    assert "loadMessages(currentCustomerId, true);\n    showToast(successMsg" in src.replace("\r\n", "\n")
    assert src.count("loadMessages(currentCustomerId, false)") == 1  # loadMoreMessages only
