"""Install -> discover -> seeded upgrade -> restart -> rollback -> uninstall -> reinstall, on a real host.

Stages share one disposable host per scenario and run in file order; a failure in an early stage
is expected to cascade. Every install here is the isolated, non-interactive, force-only path
(``Host.force_install``), never the ordinary user install. See tests_release/README.md for the command and what is NOT covered.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from conftest import PLUGIN, OLD_VERSION, tree_hashes
from lifecycle_checks import config_enabled as parse_enabled

EXPECTED_TOOLS = sorted([
    "hermes_notes_search", "hermes_notes_read", "hermes_notes_create", "hermes_notes_update",
    "hermes_notes_folders", "hermes_notes_add_to_list", "hermes_notes_digest", "hermes_notes_save_chat",
    "hermes_notes_send_checklist", "hermes_notes_delete_preview", "hermes_notes_delete_confirm",
])
STATE: dict = {}


def git_blob_hashes(origin, rev: str) -> dict[str, str]:
    out = subprocess.run(["git", "ls-tree", "-r", rev], cwd=origin, capture_output=True, text=True, check=True).stdout
    return {line.split("\t", 1)[1]: line.split()[2] for line in out.splitlines()}


def installed_blob_hashes(plugin_dir, paths) -> dict[str, str]:
    out = {}
    for rel in paths:
        target = plugin_dir / rel
        out[rel] = subprocess.run(["git", "hash-object", str(target)], capture_output=True, text=True,
                                  check=True).stdout.strip() if target.is_file() else None
    return out


def config_enabled(host) -> list:
    path = host.hermes_home / "config.yaml"
    return parse_enabled(path.read_text() if path.exists() else "")


# ------------------------------------------------------------------ origin --

def test_origin_is_the_checked_out_seed(release_env):
    e = release_env
    assert e["seed"] == e["source_repo_head"], "disposable origin must be this checkout's HEAD"
    assert e["new_tree"] == e["seed_tree"], "upgrade target tree must equal the seed tree byte for byte"
    assert e["current_version"] and e["current_version"] != OLD_VERSION
    diff = subprocess.run(["git", "diff", "--name-only", e["old"], e["new"]], cwd=e["origin"],
                          capture_output=True, text=True, check=True).stdout.split()
    assert sorted(diff) == ["dashboard/manifest.json", "plugin.yaml"], "older revision differs only in version strings"


# ------------------------------------------------- clean install, host A --

def test_clean_install_discovery_and_tool_registration(release_env, make_host):
    e, host = release_env, make_host("clean")
    assert not host.plugin_dir.exists()
    before = host.probe("discover")
    assert before["plugin"] is None and before["tools"] == []
    # Force-only in a disposable home: the host's install scan returns a caution verdict for community
    # sources (see tests_release/README.md). Fails fast if --enable exits 0 but leaves the plugin disabled.
    host.force_install(e["origin_url"])
    meta = host.install_metadata()[PLUGIN]
    assert meta["revision"] == e["new"] and meta["source"] == e["origin_url"]
    blobs = git_blob_hashes(e["origin"], e["new"])
    assert installed_blob_hashes(host.plugin_dir, blobs) == blobs, "installed files must equal the origin commit"
    assert PLUGIN in config_enabled(host)
    found = host.probe("discover")
    assert found["hermes_home"] == str(host.hermes_home)
    assert found["plugin"]["enabled"] is True and found["plugin"]["error"] is None
    assert found["plugin"]["source"] == "user" and found["plugin"]["version"] == e["current_version"]
    assert found["plugin"]["tools"] == len(EXPECTED_TOOLS) and found["plugin"]["hooks"] == 1
    assert found["tools"] == EXPECTED_TOOLS
    assert found["tool_modules"] and all(m.startswith("hermes_plugins.hermes_notes") for m in found["tool_modules"])
    assert found["dashboard_dir"] == str(host.plugin_dir / "dashboard")
    assert found["health"]["ok"] is True and found["health"]["version"] == e["current_version"]
    assert found["health"]["store"] == str(host.store)
    assert found["health"]["inbox_bridge"]["status"] == "unavailable"  # no other plugin installed
    listing = host.cli("plugins", "list", "--plain").stdout
    assert PLUGIN in listing
    STATE["clean_discover"] = found


# --------------------------------------------- seeded upgrade lifecycle, host B --

@pytest.fixture(scope="module")
def life(make_host):
    return make_host("lifecycle")


def test_install_older_revision_and_seed_notebook(release_env, life):
    e = release_env
    refused = life.cli("plugins", "update", PLUGIN, ok=False)
    assert refused.returncode != 0  # nothing installed yet
    life.force_install(e["origin_url"], ref=e["old"])
    assert life.install_metadata()[PLUGIN]["revision"] == e["old"]
    pinned = life.cli("plugins", "update", PLUGIN, "--force", ok=False)
    assert pinned.returncode != 0 and "pinned" in pinned.stdout + pinned.stderr
    found = life.probe("discover")
    assert found["plugin"]["version"] == OLD_VERSION and found["tools"] == EXPECTED_TOOLS
    seeded = life.probe("seed")
    STATE["seed"] = seeded
    STATE["store_after_seed"] = tree_hashes(life.store, skip=(".lock",))
    assert any(k.startswith("attachments/") and k.endswith(".bin") for k in STATE["store_after_seed"])
    assert "lock.json" in STATE["store_after_seed"]


def _assert_notebook(life, version):
    s = STATE["seed"]
    got = life.probe("verify", s)
    assert got["version"] == version
    assert "alpha body" in got["plain_text"] and s["ids"]["plain"] in got["search_text"]
    assert got["attachment_status"] == 200 and got["attachment_sha256"] == s["attachment_sha256"]
    assert got["locked_flag"] is True and got["locked_html"] == "" and got["locked_enc"] == s["enc"]
    assert "plaintext that is replaced" not in got["locked_tool_text"]
    assert s["enc"]["ct"] not in got["locked_tool_text"], "agent tools must never return locked ciphertext"
    return got


def test_seeded_upgrade_preserves_notebook(release_env, life):
    e = release_env
    _assert_notebook(life, OLD_VERSION)
    # A --ref install is pinned; the host refuses `plugins update` and directs pinned installs to
    # `install --force --ref <sha>`, so that is the supported upgrade path exercised here.
    proc = life.force_install(e["origin_url"], ref=e["new"])
    assert life.install_metadata()[PLUGIN]["revision"] == e["new"], proc.stdout[-2000:]
    blobs = git_blob_hashes(e["origin"], e["new"])
    assert installed_blob_hashes(life.plugin_dir, blobs) == blobs
    assert PLUGIN in config_enabled(life)
    _assert_notebook(life, e["current_version"])
    assert tree_hashes(life.store, skip=(".lock",)) == STATE["store_after_seed"], "upgrade must not rewrite the store"


def test_restart_persists_edit(release_env, life):
    s = STATE["seed"]
    out = life.probe("edit", {"id": s["ids"]["plain"], "text": "edit-before-restart"})
    assert "error" not in out, out
    got = _assert_notebook(life, release_env["current_version"])  # fresh interpreter = restart
    assert "edit-before-restart" in got["plain_html"]
    STATE["store_after_edit"] = tree_hashes(life.store, skip=(".lock",))


def test_rollback_to_older_revision_keeps_data(release_env, life):
    e = release_env
    life.force_install(e["origin_url"], ref=e["old"])
    assert life.install_metadata()[PLUGIN]["revision"] == e["old"]
    got = _assert_notebook(life, OLD_VERSION)
    assert "edit-before-restart" in got["plain_html"]
    life.force_install(e["origin_url"], ref=e["new"])
    assert life.install_metadata()[PLUGIN]["revision"] == e["new"]
    _assert_notebook(life, e["current_version"])
    assert tree_hashes(life.store, skip=(".lock",)) == STATE["store_after_edit"]


def test_uninstall_preserves_data_then_reinstall_restores(release_env, life):
    e = release_env
    before = tree_hashes(life.store, skip=(".lock",))
    life.cli("plugins", "remove", PLUGIN)
    assert not life.plugin_dir.exists()
    assert PLUGIN not in life.install_metadata()
    assert PLUGIN not in config_enabled(life)
    gone = life.probe("discover")
    assert gone["plugin"] is None and gone["tools"] == [] and gone["health"] is None
    assert tree_hashes(life.store, skip=(".lock",)) == before, "uninstall must leave every note file untouched"
    life.force_install(e["origin_url"])
    got = _assert_notebook(life, e["current_version"])
    assert "edit-before-restart" in got["plain_html"]
    STATE["final_store_files"] = sorted(before)


# ------------------------------------------------------------- isolation --

def test_no_network_attempts_and_paths_stay_disposable(release_env, make_host):
    e = release_env
    attempts = e["netlog"].read_text().splitlines()
    assert attempts == [], f"host interpreters attempted network connections: {attempts[:5]}"
    root = str(e["root"])
    for name in ("clean", "lifecycle"):
        meta = json.loads((e["root"] / name / "home/.hermes/plugins/.install-metadata.json").read_text())
        assert all(v["source"].startswith(f"file://{root}") for v in meta.values())
    (e["root"] / "stages.json").write_text(json.dumps({k: v for k, v in STATE.items()}, indent=2, default=str))
