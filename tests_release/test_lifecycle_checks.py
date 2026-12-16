"""Isolated unit checks for lifecycle_checks.py. No Hermes host, CLI or network is used."""
from __future__ import annotations

import errno
import hashlib
import re
import subprocess
from pathlib import Path

import pytest

import lifecycle_checks as lc

ENABLED = "plugins:\n  enabled:\n  - hermes-notes\n  disabled: []\n"
COLD_CONFIG = "plugins:\n  enabled: []\n  disabled: []\n"
COLD_STDOUT = ("✓ Installed hermes-notes\n"
               "⚠ Python deps: dependency resolution failed: uv offline, no cached wheel for markdown-it-py\n"
               "Plugin 'hermes-notes' installed but not enabled.\n")


def test_cold_activation_with_exit_zero_fails_fast_with_dependency_evidence():
    with pytest.raises(lc.ColdActivationFailure) as caught:
        lc.check_activation("hermes-notes", 0, COLD_STDOUT, "", COLD_CONFIG)
    msg = str(caught.value)
    assert msg.startswith("COLD ACTIVATION FAILURE")
    assert "dependency resolution failed" in msg and "installed but not enabled" in msg
    assert "Do not retry" in msg
    assert "Installed hermes-notes" not in msg  # only dependency/failure lines are quoted


def test_cold_activation_without_config_file_or_output_still_fails():
    with pytest.raises(lc.ColdActivationFailure, match="printed no dependency or failure lines"):
        lc.check_activation("hermes-notes", 0, "", "", "")


def test_cold_activation_failure_is_an_assertion_so_pytest_reports_it():
    assert issubclass(lc.ColdActivationFailure, AssertionError)


def test_enabled_install_and_nonzero_exit_pass_through():
    lc.check_activation("hermes-notes", 0, "ok", "", ENABLED)
    lc.check_activation("hermes-notes", 1, COLD_STDOUT, "", COLD_CONFIG)  # cli(ok=True) already reports it


def test_config_enabled_reads_only_the_enabled_block():
    text = "plugins:\n  enabled:\n  - a.b\n  - hermes-notes\n  disabled:\n  - other\n"
    assert lc.config_enabled(text) == ["a.b", "hermes-notes"]
    assert lc.config_enabled("") == []
    assert lc.config_enabled('plugins: {enabled: [hermes-notes]}') == ['hermes-notes']
    assert lc.config_enabled('other: {enabled: [hermes-notes]}') == []
    assert lc.config_enabled('plugins: {enabled: false}') == []


def test_lifecycle_stages_never_override_a_failed_activation():
    here = Path(__file__).resolve().parent
    source = (here / "test_lifecycle.py").read_text() + (here / "conftest.py").read_text()
    assert '"install"' not in (here / "test_lifecycle.py").read_text(), "installs go through Host.force_install"
    for override in ('"enable"', "--no-deps", "--allow-tool-override", "--skip"):
        assert override not in source, override
    assert lc.FORCE_ONLY_FLAGS == ("--force", "--enable", "--yes-deps")
    assert "not an ordinary install" in lc.INSTALL_MODE


@pytest.mark.parametrize("out, verdict", [
    (f"errno {errno.EPERM} PermissionError", "proven"),
    (f"errno {errno.EACCES} PermissionError", "proven"),
    (f"errno {errno.ETIMEDOUT} TimeoutError", "not_proven"),
    ("errno 0 TimeoutError", "not_proven"),
    (f"errno {errno.EHOSTUNREACH} OSError", "not_proven"),
    ("", "not_proven"),
    ("connected", "absent"),
])
def test_classify_net_probe(out, verdict):
    assert lc.classify_net_probe(out + "\n")["os_network_denial"] == verdict


def test_network_probe_bypasses_python_guard_and_targets_test_net(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"])
        return subprocess.CompletedProcess(cmd, 0, f"errno {errno.EPERM} PermissionError\n", "")

    monkeypatch.setattr(lc.subprocess, "run", fake_run)
    got = lc.os_network_probe(python="/fake/python")
    assert seen["cmd"][:4] == ["/fake/python", "-I", "-S", "-c"] and seen["cmd"][5:7] == ["192.0.2.1", "9"]
    assert set(seen["env"]) == {"PATH"}  # no PYTHONPATH, so the sitecustomize guard cannot load
    assert got["os_network_denial"] == "proven" and got["python_guard"] == "sitecustomize"


def test_cache_manifest_digest_is_stable_and_content_sensitive(tmp_path):
    cache = tmp_path / "uv"
    (cache / "wheels").mkdir(parents=True)
    (cache / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n")
    (cache / "wheels" / "a.whl").write_bytes(b"one")
    (cache / "link").symlink_to("wheels/a.whl")
    first = lc.cache_manifest_digest(cache)
    assert first["entries"] == 3 and re.fullmatch(r"[0-9a-f]{64}", first["sha256"])
    assert lc.cache_manifest_digest(cache) == first
    (cache / "wheels" / "a.whl").write_bytes(b"two")
    assert lc.cache_manifest_digest(cache)["sha256"] != first["sha256"]


def test_archive_provenance(tmp_path):
    assert lc.archive_provenance(None) == {"status": "not provided"}
    zip_path = tmp_path / "release.zip"
    zip_path.write_bytes(b"PK synthetic")
    assert lc.archive_provenance(str(zip_path)) == {
        "status": "hashed", "name": "release.zip", "sha256": hashlib.sha256(b"PK synthetic").hexdigest()}
