"""Pure helpers for the release lifecycle harness: activation check and receipt provenance.

Uses PyYAML for host configuration and no Hermes imports, so ``test_lifecycle_checks.py`` can unit-test them without a
host checkout, a Hermes CLI or the network.
"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

# Every `hermes plugins install` in this harness uses these flags. They are only acceptable in a
# disposable, non-interactive home. They are not the ordinary user install path (see README).
FORCE_ONLY_FLAGS = ("--force", "--enable", "--yes-deps")
INSTALL_MODE = "isolated-noninteractive-force-only (not an ordinary install)"

# RFC 5737 TEST-NET-1: documentation-only, never routed to a real service.
NET_PROBE_ADDRESS = ("192.0.2.1", 9)
_NET_PROBE = (
    "import socket, sys\n"
    "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.settimeout(float(sys.argv[3]))\n"
    "try:\n"
    "    s.connect((sys.argv[1], int(sys.argv[2]))); print('connected')\n"
    "except OSError as exc:\n"
    "    print('errno', exc.errno or 0, type(exc).__name__)\n"
)
_OS_DENIED = {errno.EPERM, errno.EACCES}
_DEP_LINE = re.compile(r"depend|deps|\buv\b|pip|resolv|offline|admission|not enabled|disabled|fail|error", re.I)


class ColdActivationFailure(AssertionError):
    """`hermes plugins install --enable` exited 0 but the plugin did not end up enabled."""


def config_enabled(config_text: str) -> list[str]:
    """Resolve only the real plugins.enabled list, including inline YAML."""
    import yaml
    data = yaml.safe_load(config_text)
    plugins = data.get("plugins") if isinstance(data, dict) else None
    enabled = plugins.get("enabled") if isinstance(plugins, dict) else None
    return [name for name in enabled if isinstance(name, str)] if isinstance(enabled, list) else []


def check_activation(plugin: str, returncode: int, stdout: str, stderr: str, config_text: str) -> None:
    """Fail fast, with a diagnostic, when an ``--enable`` install leaves *plugin* disabled.

    The harness never retries, re-enables, or adds override flags after this failure. A cold
    activation failure is a blocker to report.
    """
    if returncode != 0 or plugin in config_enabled(config_text):
        return
    lines = [ln.strip() for ln in (stdout + "\n" + stderr).splitlines() if _DEP_LINE.search(ln)]
    evidence = "\n  ".join(lines[-20:]) or "(the CLI printed no dependency or failure lines)"
    raise ColdActivationFailure(
        f"COLD ACTIVATION FAILURE: `hermes plugins install ... --enable` exited 0 but {plugin!r} is not in "
        f"plugins.enabled. Python dependency activation most likely failed (an incomplete or cold uv cache "
        f"under an offline sandbox). Blocker: report it. Do not retry with `plugins enable`, --no-deps or "
        f"other overrides.\n  {evidence}"
    )


def classify_net_probe(output: str) -> dict:
    """Turn the unguarded child's connect outcome into a receipt entry."""
    out = output.strip()
    if out == "connected":
        return {"os_network_denial": "absent", "detail": out}
    match = re.match(r"errno (\d+) (\w+)", out)
    if match and int(match.group(1)) in _OS_DENIED:
        return {"os_network_denial": "proven", "detail": out}
    return {"os_network_denial": "not_proven", "detail": out or "no output"}


def os_network_probe(python: str = sys.executable, address=NET_PROBE_ADDRESS, timeout: float = 2.0) -> dict:
    """Try one outbound TCP connect from a child interpreter that skips site and sitecustomize
    (``-I -S``), so the release harness's Python guard cannot be what refuses it. Only an
    EPERM/EACCES refusal counts as proof that the OS sandbox denies child-process network access.
    """
    proc = subprocess.run([python, "-I", "-S", "-c", _NET_PROBE, address[0], str(address[1]), str(timeout)],
                          capture_output=True, text=True, timeout=timeout + 10, stdin=subprocess.DEVNULL,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    result = classify_net_probe(proc.stdout)
    result.update(target=f"{address[0]}:{address[1]} (RFC 5737 TEST-NET-1)", python_guard="sitecustomize",
                  probe="child interpreter with -I -S (Python guard not loaded)")
    return result


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cache_manifest_digest(root: Path) -> dict:
    """sha256 over the sorted ``<sha256|link:target>  <relpath>`` lines of every entry in a cache tree."""
    lines = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            lines.append(f"link:{os.readlink(path)}  {rel}")
        elif path.is_file():
            lines.append(f"{file_sha256(path)}  {rel}")
    return {"sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(), "entries": len(lines)}


def archive_provenance(path: str | None) -> dict:
    if not path:
        return {"status": "not provided"}
    target = Path(path)
    return {"status": "hashed", "name": target.name, "sha256": file_sha256(target)}
