"""P0 XSS regression: hostile payloads through escaping helpers + guards against reintroduced raw sinks."""
import os, shutil, subprocess, pytest

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_p0_xss_payloads_and_sink_guards():
    r = subprocess.run(["node", os.path.join(HERE, "p0_xss_check.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr or r.stdout


def test_csp_has_hardening_directives():
    src = open(os.path.join(HERE, "..", "main.py"), encoding="utf8").read()
    for d in ("object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'self'", "upgrade-insecure-requests"):
        assert d in src, d
    # enforced policy still has unsafe-inline until inline handlers are migrated; Report-Only is strict
    assert "script-src-attr 'none'" in src
