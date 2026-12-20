"""Onboarding must save a dedicated number's Phone Number ID and token, not drop them."""
import json
import os
import shutil
import subprocess

import pytest

PAGE = os.path.join(os.path.dirname(__file__), "..", "..", "static", "onboarding.html")

HARNESS = r"""
const html = require('fs').readFileSync(process.argv[2], 'utf8');
const script = html.split('<script>').pop().split('</script>')[0];
const scenario = JSON.parse(process.argv[3]);
const els = {}, calls = [];
function el(id) {
  return els[id] || (els[id] = { id, value: '', textContent: '', innerHTML: '', style: {}, disabled: false,
    classList: { add() {}, remove() {} }, addEventListener() {} });
}
global.document = { getElementById: el, querySelectorAll: () => [] };
global.window = { scrollTo() {} };
global.localStorage = { getItem: k => k === 'wazi_token' ? 't' : '' };
global.setTimeout = () => 0;
global.fetch = async (path, opts = {}) => {
  calls.push([opts.method || 'GET', path, opts.body || '']);
  const patch = path === '/me' && String(opts.body).includes('whatsapp_phone_id');
  if (patch && scenario.saveFails) return { ok: false, json: async () => ({ detail: 'Already registered.' }) };
  return { ok: true, json: async () => ({ ok: scenario.testOk !== false }) };
};
Object.entries(scenario.fields).forEach(([k, v]) => { el(k).value = v; });
eval(script + `;(async () => {
  const allowed = validate(4);
  if (allowed) await launch();
  console.log(JSON.stringify({ allowed, calls, creds: el('creds-box').innerHTML,
    launchError: el('e-launch').textContent, waError: el('e-wa').textContent, token: el('f-token').value }));
})()`);
"""

OWN = {"f-connection": "dedicated", "f-phone-id": "123", "f-token": "EAAsecret", "f-prod-name": "Cake"}


def _run(tmp_path, fields, **extra):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    harness = tmp_path / "h.js"
    harness.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(["node", str(harness), PAGE, json.dumps({"fields": fields, **extra})],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_own_number_is_saved_before_anything_else(tmp_path):
    r = _run(tmp_path, OWN)
    method, path, body = r["calls"][0]
    assert (method, path) == ("PATCH", "/me")
    assert json.loads(body) == {"whatsapp_phone_id": "123", "whatsapp_token": "EAAsecret"}
    assert "Dedicated Number ✓" in r["creds"] and r["token"] == ""
    assert all("EAAsecret" not in c[1] for c in r["calls"])


def test_failed_save_stops_the_launch_and_shows_why(tmp_path):
    r = _run(tmp_path, OWN, saveFails=True)
    assert len(r["calls"]) == 1 and "Already registered" in r["launchError"] and r["creds"] == ""


def test_failed_connection_check_is_not_reported_as_connected(tmp_path):
    r = _run(tmp_path, OWN, testOk=False)
    assert "connection check failed" in r["creds"] and "Dedicated Number ✓" not in r["creds"]


def test_one_field_only_is_refused(tmp_path):
    r = _run(tmp_path, {**OWN, "f-token": ""})
    assert r["allowed"] is False and r["waError"] and r["calls"] == []


def test_empty_fields_mean_later_and_save_nothing(tmp_path):
    r = _run(tmp_path, {**OWN, "f-phone-id": "", "f-token": ""})
    assert not any("whatsapp_phone_id" in c[2] for c in r["calls"])
    assert "Not connected yet" in r["creds"]


def test_shared_number_is_unchanged(tmp_path):
    r = _run(tmp_path, {"f-connection": "shared", "f-prod-name": "Cake"})
    assert not any("whatsapp" in c[1] or "whatsapp_phone_id" in c[2] for c in r["calls"])
    assert "WaziBot Shared Number ✓" in r["creds"]
