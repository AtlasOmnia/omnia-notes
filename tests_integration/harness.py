"""Shared harness for Notes <-> Inbox bridge integration tests and fixture capture.

Real pieces: the production dashboard entry modules of BOTH plugins (loaded by
path exactly as Hermes loads them), the real Inbox store/send/pairing code, the
real Notes store, real per-profile config files, and Hermes core's own profile
home override. The only synthetic piece is the outer dashboard gate: a test
middleware that requires a fixture login header and selects an allowlisted
profile home, standing in for Hermes's authenticated dashboard + profile scope.

Nothing here touches a live home, store, config, network or installed plugin:
every path is under the pytest basetemp passed in as ``root``.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import yaml
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

NOTES_SRC = Path(__file__).resolve().parents[1]
INBOX_ENV = "OMNIA_INBOX_SOURCE"  # test-only: where the sibling clone lives
NOTES = "/api/plugins/hermes-notes"
INBOX = "/api/plugins/omnia-inbox/v1"
INTENT = {"X-Omnia-Inbox-Intent": "state"}


def inbox_source() -> Path:
    value = os.environ.get(INBOX_ENV)
    if not value or not (Path(value) / "omnia_inbox" / "bridge.py").is_file():
        raise RuntimeError(f"set {INBOX_ENV} to the omnia-inbox implementation clone")
    return Path(value).resolve()


def load_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class World:
    """Three profiles: default (owner), worker (routes to owner), other (own inbox)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.default = self.root / ".hermes"
        self.homes = {"default": self.default,
                      "worker": self.default / "profiles" / "worker",
                      "other": self.default / "profiles" / "other"}
        self.settings = {name: {} for name in self.homes}
        self.enabled = {name: ["omnia-inbox", "hermes-notes"] for name in self.homes}
        self.settings["worker"]["owner_inbox_home"] = str(self.default)
        self.notes_dir = self.root / "notes-store"
        self.inbox_src = inbox_source()
        for home in self.homes.values():
            (home / "plugins").mkdir(parents=True, exist_ok=True)
            (home / "plugins" / "omnia-inbox").symlink_to(self.inbox_src, target_is_directory=True)
            (home / "plugins" / "hermes-notes").symlink_to(NOTES_SRC, target_is_directory=True)
            (home / "artifacts").mkdir(exist_ok=True)
        self.write()

    def write(self):
        for name, home in self.homes.items():
            cfg = {"plugins": {"enabled": list(self.enabled[name]), "isolation": "in_process",
                               "entries": {"omnia-inbox": {"settings": dict(self.settings[name])}}}}
            (home / "config.yaml").write_text(yaml.safe_dump(cfg))


def environment(monkeypatch, world: World):
    monkeypatch.setenv("HOME", str(world.root))
    monkeypatch.setenv("HERMES_HOME", str(world.default))
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    for key in ("HERMES_PROFILE", "HERMES_PROFILE_NAME", "HERMES_PLUGIN_HOST_PROCESS"):
        monkeypatch.delenv(key, raising=False)


def build_app(world: World):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    inbox_entry = load_path("_fixture_inbox_dashboard_entry", world.inbox_src / "dashboard" / "plugin_api.py")
    notes_api = load_path("_fixture_notes_plugin_api", NOTES_SRC / "dashboard" / "plugin_api.py")
    app = FastAPI()

    @app.middleware("http")
    async def fixture_dashboard_gate(request, call_next):
        # Stand-in for Hermes's authenticated dashboard + profile scope.
        if request.headers.get("x-fixture-login") != "signed-in":
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        profile = request.query_params.get("profile", "default")
        if profile not in world.homes:
            return JSONResponse({"detail": "invalid profile"}, status_code=400)
        world.write()
        token = set_hermes_home_override(world.homes[profile])
        if request.headers.get("x-fixture-user"):
            request.state.session = SimpleNamespace(user_id=request.headers["x-fixture-user"],
                                                   provider=request.headers.get("x-fixture-provider", "fixture"))
        try:
            return await call_next(request)
        finally:
            reset_hermes_home_override(token)

    app.include_router(notes_api.router, prefix=NOTES)
    app.include_router(inbox_entry.router, prefix="/api/plugins/omnia-inbox")
    package = "_omnia_inbox_" + hashlib.sha256(str(world.inbox_src).encode()).hexdigest()[:16]
    client = TestClient(app, headers={"x-fixture-login": "signed-in"})
    return client, notes_api, package


def inbox_module(package: str, name: str):
    import importlib
    return importlib.import_module(package + "." + name)


def send_report(world: World, package: str, profile="default", subject="Weekly metrics",
                body="# Weekly metrics\n\n| metric | value |\n|---|---|\n| widgets | 42 |\n\nSee attached.",
                attachment=b"label,value\nwidgets,42\n", filename="metrics.csv", **kwargs):
    """Real ingestion: the plugin's own send path under the profile's own scope."""
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    send = inbox_module(package, "send")
    home = world.homes[profile]
    params = {"subject": subject, "body": body}
    if attachment is not None:
        path = home / "artifacts" / filename
        path.write_bytes(attachment)
        params["attachments"] = [str(path)]
    params.update(kwargs.pop("params", {}))
    world.write()
    token = set_hermes_home_override(home)
    try:
        result = send.safe_deliver(params, **kwargs)
    finally:
        reset_hermes_home_override(token)
    assert result["status"] in ("accepted", "suppressed"), result
    return result


def owner_store(world: World, package: str, profile="default"):
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    host = inbox_module(package, "host")

    class Scoped:
        def __getattr__(self, attr):
            def call(*args, **kwargs):
                world.write()
                token = set_hermes_home_override(world.homes[profile])
                try:
                    return getattr(host.service(world.homes[profile]), attr)(*args, **kwargs)
                finally:
                    reset_hermes_home_override(token)
            return call
    return Scoped()


def pair_device(world: World, package: str, profile: str, identity="phone-1") -> str:
    pairing = inbox_module(package, "pairing")
    store = pairing.PairingStore(world.homes[profile])
    request = store.request("Fixture phone", identity, "iPhone")
    store.approve(request["request_id"], request["code"])
    return store.complete(identity, request_id=request["request_id"])["device_key"]


def store_fingerprint(world: World, profile="default"):
    """Hash of immutable report rows + object bytes (state/holds excluded by design)."""
    import sqlite3
    root = world.homes[profile] / "omnia-inbox"
    db = sqlite3.connect(root / "inbox.db")
    try:
        rows = db.execute("SELECT id, content, digest, deleted FROM deliveries ORDER BY id").fetchall()
        atts = db.execute("SELECT id, delivery_id, sha256, object_id, size FROM attachments ORDER BY id").fetchall()
    finally:
        db.close()
    objects = sorted((p.name, hashlib.sha256(p.read_bytes()).hexdigest()) for p in (root / "objects").iterdir())
    return hashlib.sha256(repr((rows, atts, objects)).encode()).hexdigest()
