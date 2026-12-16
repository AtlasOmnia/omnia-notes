"""In-process probe run by the release lifecycle harness inside a FRESH host interpreter.

Every call is a new process, so consecutive calls are a real host restart: the
plugin is rediscovered from the isolated HERMES_HOME by Hermes's own PluginManager,
tools are looked up in Hermes's own tool registry, and the dashboard API is mounted
by Hermes's own ``_mount_one_plugin_api`` on a scratch FastAPI app (the live,
authenticated dashboard server is not started).

Usage: python probe.py ACTION [JSON-ARGS]   -> prints one ``PROBE-RESULT {json}`` line.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path

PLUGIN = "hermes-notes"
API = "/api/plugins/hermes-notes"


def _home_guard() -> None:
    from hermes_constants import get_hermes_home

    root = os.environ["NOTES_RELEASE_ROOT"]
    for label, value in (("HOME", str(Path.home())), ("HERMES_HOME", str(get_hermes_home()))):
        if not os.path.realpath(value).startswith(os.path.realpath(root) + os.sep):
            raise SystemExit(f"isolation breach: {label} resolves outside the disposable root")


def _manager():
    from hermes_cli.plugins import get_plugin_manager

    manager = get_plugin_manager()
    manager.discover_and_load(force=True)
    return manager


def _tool(name: str, args: dict) -> dict:
    from tools.registry import registry

    entry = registry.get_entry(name)
    if entry is None:
        raise SystemExit(f"tool {name} is not registered")
    return json.loads(entry.handler(args))


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from hermes_cli.web_server import _get_dashboard_plugins
    from hermes_cli.web_server_dashboard import _mount_one_plugin_api

    plugins = [p for p in _get_dashboard_plugins(force_rescan=True) if p.get("name") == PLUGIN]
    if not plugins:
        return None, None
    app = FastAPI()
    mounted = _mount_one_plugin_api(app, plugins[0], {PLUGIN}, set())
    return (TestClient(app) if mounted else None), plugins[0]


def discover(_: dict) -> dict:
    from hermes_constants import get_hermes_home
    from tools.registry import registry

    info = [p for p in _manager().list_plugins() if p.get("name") == PLUGIN]
    client, dash = _client()
    health = client.get(API + "/health").json() if client else None
    return {
        "hermes_home": str(get_hermes_home()),
        "plugin": info[0] if info else None,
        "tools": sorted(registry.get_tool_names_for_toolset(PLUGIN)),
        "tool_modules": sorted({registry.get_entry(n).handler.__module__ for n in registry.get_tool_names_for_toolset(PLUGIN)}),
        "dashboard_dir": dash.get("_dir") if dash else None,
        "health": health,
    }


def seed(args: dict) -> dict:
    """Seed a synthetic notebook through the plugin's own tools and dashboard API."""
    _manager()
    plain = _tool("hermes_notes_create", {"text": "Release fixture plain\nalpha body #fixture"})
    target = _tool("hermes_notes_create", {"text": "Release fixture attachment\nholds one file"})
    to_lock = _tool("hermes_notes_create", {"text": "Release fixture locked\nplaintext that is replaced"})
    ids = {k: (v.get("note") or v).get("id") for k, v in (("plain", plain), ("attachment", target), ("locked", to_lock))}
    client, _ = _client()
    blob = bytes(range(256)) * 37 + b"synthetic-attachment-end"
    up = client.post(f"{API}/notes/{ids['attachment']}/attachments",
                     files={"file": ("fixture.bin", blob, "application/octet-stream")})
    assert up.status_code == 200, up.text
    att = up.json().get("attachment") or up.json()
    note = client.get(f"{API}/notes/{ids['attachment']}").json()
    html = note["html"] + f'<span class="hn-file" data-hn-att="{att["id"]}">fixture.bin</span>'
    put = client.put(f"{API}/notes/{ids['attachment']}", json={"html": html, "base_rev": note.get("rev")})
    assert put.status_code == 200, put.text
    b64 = lambda n: base64.b64encode(hashlib.sha256(str(n).encode()).digest() * 2).decode()
    lock = client.put(API + "/lock", json={"salt": b64("salt")[:24], "iter": 200_000,
                                           "check": {"iv": b64("civ")[:16], "ct": b64("check")}})
    assert lock.status_code == 200, lock.text
    enc = {"iv": b64("iv")[:16], "ct": b64("opaque-locked-ciphertext").rstrip("=") + b64("more")}
    locked = client.put(f"{API}/notes/{ids['locked']}", json={"locked": True, "enc": enc, "title": "Locked fixture"})
    assert locked.status_code == 200, locked.text
    return {"ids": ids, "attachment_id": att["id"], "attachment_sha256": hashlib.sha256(blob).hexdigest(),
            "enc": enc}


def verify(args: dict) -> dict:
    """Read the seeded notebook back through tools and API in this fresh process."""
    _manager()
    ids, att_id = args["ids"], args["attachment_id"]
    plain = _tool("hermes_notes_read", {"id": ids["plain"]})
    locked_read = _tool("hermes_notes_read", {"id": ids["locked"]})
    search = _tool("hermes_notes_search", {"query": "alpha"})
    client, _ = _client()
    health = client.get(API + "/health").json()
    att = client.get(f"{API}/attachments/{att_id}")
    locked_note = client.get(f"{API}/notes/{ids['locked']}").json()
    edited = client.get(f"{API}/notes/{ids['plain']}").json()
    return {
        "version": health.get("version"),
        "plain_text": json.dumps(plain),
        "search_text": json.dumps(search),
        "locked_tool_text": json.dumps(locked_read),
        "attachment_status": att.status_code,
        "attachment_sha256": hashlib.sha256(base64.b64decode(att.json().get("data", ""))).hexdigest(),
        "locked_enc": locked_note.get("enc"),
        "locked_flag": locked_note.get("locked"),
        "locked_html": locked_note.get("html"),
        "plain_html": edited.get("html"),
    }


def edit(args: dict) -> dict:
    _manager()
    return _tool("hermes_notes_update", {"id": args["id"], "mode": "append", "text": args["text"]})


ACTIONS = {"discover": discover, "seed": seed, "verify": verify, "edit": edit}

if __name__ == "__main__":
    _home_guard()
    result = ACTIONS[sys.argv[1]](json.loads(sys.argv[2]) if len(sys.argv) > 2 else {})
    print("PROBE-RESULT " + json.dumps(result, default=str))
