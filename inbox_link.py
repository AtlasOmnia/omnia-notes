"""Explicit, capability-gated loader for the optional Omnia Inbox bridge.

The counterpart is located ONLY at ``<host HERMES_HOME>/plugins/omnia-inbox``
(the same per-profile plugin directory Hermes itself scans) and only when that
profile's config enables ``omnia-inbox``. No environment variable, request
field, model argument or user path can redirect it. The bridge module must
declare ``BRIDGE_API == 2`` (store-scoped holders, reader grant) and expose its
entry points (``open_scope``, ``routing``, ``ask_draft``, ``BridgeError``);
anything else, including a hot-upgrade skew against an older already-imported
package, fails closed with a typed ``counterpart_incompatible`` status.

It is loaded under the Inbox's own path-unique package name
(``_omnia_inbox_<sha256(resolved root)[:16]>``), so in-process it reuses the
exact module objects the Inbox dashboard router already loaded.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import re
import sys
from pathlib import Path

COUNTERPART = "omnia-inbox"
SUPPORTED_BRIDGE_API = 2


class LinkUnavailable(Exception):
    def __init__(self, code: str, status: int = 503):
        super().__init__(code)
        self.code, self.status = code, status


def _host_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
    except ImportError:
        raise LinkUnavailable("host_surface_unavailable") from None
    return Path(get_hermes_home()).absolute()


def _enabled() -> bool:
    try:
        from hermes_cli.config import load_config_readonly
    except ImportError:
        raise LinkUnavailable("host_surface_unavailable") from None
    cfg = (load_config_readonly() or {}).get("plugins", {}) or {}
    entry = (cfg.get("entries", {}) or {}).get(COUNTERPART, {}) or {}
    return (COUNTERPART in (cfg.get("enabled") or []) and COUNTERPART not in (cfg.get("disabled") or [])
            and entry.get("enabled", True) is not False)


def load_bridge():
    home = _host_home()
    if not _enabled():
        raise LinkUnavailable("counterpart_disabled", 404)
    plugin_dir = home / "plugins" / COUNTERPART
    manifest = plugin_dir / "plugin.yaml"
    if not manifest.is_file():
        raise LinkUnavailable("counterpart_missing", 404)
    try:
        text = manifest.read_text(encoding="utf-8")
    except OSError:
        raise LinkUnavailable("counterpart_missing", 404) from None
    if not re.search(r"^name:\s*['\"]?omnia-inbox['\"]?\s*$", text, re.M):
        raise LinkUnavailable("counterpart_incompatible")
    root = plugin_dir.resolve(strict=True)
    package = root / "omnia_inbox"
    bridge_file = package / "bridge.py"
    if not bridge_file.is_file() or bridge_file.is_symlink() or not (package / "__init__.py").is_file():
        raise LinkUnavailable("counterpart_incompatible")
    name = "_omnia_inbox_" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
    try:
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, package / "__init__.py",
                                                          submodule_search_locations=[str(package)])
            if spec is None or spec.loader is None:
                raise LinkUnavailable("counterpart_incompatible")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(name, None)
                raise
        bridge = importlib.import_module(name + ".bridge")
    except LinkUnavailable:
        raise
    except Exception:
        raise LinkUnavailable("counterpart_incompatible") from None
    if getattr(bridge, "BRIDGE_API", None) != SUPPORTED_BRIDGE_API or not _contract_shape(bridge):
        raise LinkUnavailable("counterpart_incompatible")
    return bridge


ENTRY_POINTS = ("open_scope", "routing", "ask_draft")


def _contract_shape(bridge) -> bool:
    """Skew is decided HERE, once, by the counterpart's entry points; errors raised
    while calling them are never re-labelled as skew (a bug stays a bug)."""
    error = getattr(bridge, "BridgeError", None)
    return (isinstance(error, type) and issubclass(error, Exception)
            and all(callable(getattr(bridge, name, None)) for name in ENTRY_POINTS))


def status() -> dict:
    """Capability summary for /health. Performs no admission and reads no report."""
    try:
        bridge = load_bridge()
    except LinkUnavailable as exc:
        return {"status": "unavailable", "code": exc.code, "bridge_api": None}
    try:
        routing = bridge.routing()
    except bridge.BridgeError as exc:  # typed status; any other error is a bug and surfaces
        return {"status": "unavailable", "code": exc.code, "bridge_api": bridge.BRIDGE_API}
    return {"status": "ready", "bridge_api": bridge.BRIDGE_API, "features": list(bridge.FEATURES),
            "owner_profile_name": routing["owner_profile_name"], "owner_configured": routing["owner_configured"],
            "reader_granted": routing.get("reader_granted", False)}
