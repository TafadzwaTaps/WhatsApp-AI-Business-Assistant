"""Web UI: WhatsApp guidance, status panel and message template checker (static checks + node)."""
import json
import os
import shutil
import subprocess

import pytest

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "static")


def _read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        return fh.read()


HTML = _read("dashboard.html")
JS = _read("dashboard.js")
ONBOARDING = _read("onboarding.html")
BLOCK = JS[JS.index("// ── WHATSAPP STATUS + TEMPLATE CHECKER"):JS.index("// ── TEMPLATE CHECKER END")]

BIZAPP = (
    "A number already used in WhatsApp or the WhatsApp Business app must be deleted from the app "
    "before it can be connected to the Cloud API, and you can then no longer use it in the app. "
    "Save anything you need first. WaziBot does not yet support using both on one number, "
    "so use a different number if you want to keep the app."
)


def test_panel_and_disclaimer():
    assert "WhatsApp message template checker" in HTML
    assert "This checks common rules only. It cannot promise approval; Meta decides." in HTML
    for field in ("category", "language", "name", "header", "body", "footer"):
        assert f'for="tplc-{field}"' in HTML and f'id="tplc-{field}"' in HTML
    assert 'id="tplc-results" aria-live="polite"' in HTML
    assert "'/me/whatsapp/templates/check'" in BLOCK


def test_warning_ids_and_wording():
    assert f'id="wa-bizapp-warning" style="margin:4px 0 14px;">{BIZAPP}</p>' in HTML
    assert f'<span id="ob-bizapp-warning">{BIZAPP}</span>' in ONBOARDING


def test_status_panel_is_not_hard_coded():
    for text in (HTML, JS):
        assert "Connected to Shared Number" not in text
    assert "AI Ordering: <strong" not in HTML
    assert 'id="wa-status-title" style="font-weight:700;font-size:14px;margin-bottom:4px;">Checking' in HTML


def test_checker_never_parses_html_or_promises_approval():
    assert "innerHTML" not in BLOCK and "insertAdjacentHTML" not in BLOCK
    assert "approved" not in BLOCK.lower() and "will pass" not in BLOCK.lower()


NODE_SCRIPT = r"""
const assert = require('assert');
const els = {};
function mk() {
  return { textContent: '', value: '', style: {}, dataset: {}, children: [], attrs: {},
    setAttribute(k, v) { this.attrs[k] = v; }, append(...x) { this.children.push(...x); }, focus() {} };
}
const document = { getElementById: id => els[id] || (els[id] = mk()), createElement: () => mk() };
const api = new Function('document', '_getVal', 'toast', 'setLoading', 'apiFetch', BLOCK +
  ';return {tplcVariables, tplcBuildPayload, tplcRenderResult, renderWaStatus, samples: _tplcSampleValues};')(
  document, id => (els[id] ? els[id].value : ''), () => {}, () => {}, async () => null);

assert.deepStrictEqual(api.tplcVariables('Hi {{name}}, {{2}} and {{name}} {{ bad }}'), ['name', '2', ' bad ']);

document.getElementById('tplc-category').value = 'utility';
document.getElementById('tplc-body').value = 'Order {{1}} for {{2}} ready';
assert.deepStrictEqual(api.tplcBuildPayload(), { category: 'utility', body: 'Order {{1}} for {{2}} ready' });
api.samples['2'] = 'Sam';
assert.deepStrictEqual(api.tplcBuildPayload().samples, ['', 'Sam']);

const text = el => el.textContent + el.children.map(text).join(' ');
const out = document.getElementById('tplc-results');
const render = res => { out.children = []; api.tplcRenderResult(res); return text(out); };
assert(render({ result: 'no_common_issues_found', findings: [] }).includes('No common issues found'));
const warned = render({ result: 'no_common_issues_found',
  findings: [{ severity: 'warning', field: 'body', message: '<img src=x>' }] });
assert(warned.includes('review the warnings') && warned.includes('<img src=x>'));
assert(render({ result: 'likely_issues', findings: [] }).includes('Likely issues found'));

const title = () => els['wa-status-title'].textContent;
api.renderWaStatus({ whatsapp_phone_id: '1' }); assert.strictEqual(title(), 'Dedicated number configured');
api.renderWaStatus({ use_shared_number: true }); assert.strictEqual(title(), 'Using WaziBot shared number');
api.renderWaStatus({}); assert.strictEqual(title(), 'WhatsApp not configured');
api.renderWaStatus(null); assert.strictEqual(title(), 'WhatsApp status unavailable');
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_checker_behaviour():
    script = "const BLOCK = " + json.dumps(BLOCK) + ";\n" + NODE_SCRIPT
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr or r.stdout


def test_meta_panels_have_their_own_settings_tab_not_payments():
    html = _read("dashboard.html")
    meta = html.split('id="stab-meta"', 1)[1].split('id="stab-delivery"', 1)[0]
    payments = html.split('id="stab-payments"', 1)[1].split('id="stab-meta"', 1)[0]
    assert 'data-tab="meta"' in html
    for marker in ('id="set-wa-phone-id"', 'id="wa-bizapp-warning"', 'id="wa-template-checker"'):
        assert marker in meta and marker not in payments and html.count(marker) == 1
