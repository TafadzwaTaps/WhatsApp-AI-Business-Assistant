"""The profile page's password and username forms must really make the change."""
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("check", ["profile_password_check.js", "profile_username_check.js",
                                   "settings_overwrite_check.js"])
def test_profile_form(check):
    js = os.path.join(HERE, "..", "..", "static", "dashboard.js")
    r = subprocess.run(["node", os.path.join(HERE, check), js], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr or r.stdout
