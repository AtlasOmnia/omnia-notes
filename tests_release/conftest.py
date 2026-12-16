"""Disposable, offline lifecycle harness for the hermes-notes plugin on a real Hermes host.

Nothing here touches the real home, live profiles, installed plugins, remotes or the network:
  * HOME, HERMES_HOME, TMPDIR, git and npm config all point inside the pytest basetemp;
  * a sitecustomize guard refuses every AF_INET/AF_INET6 connect in host interpreters and logs it;
  * git may only use the ``file`` protocol (GIT_ALLOW_PROTOCOL), so nothing can be fetched;
  * the plugin is installed from a throwaway ``file://`` clone of this checkout's HEAD.

Required: HERMES_AGENT_SOURCE = a Hermes Agent source checkout with its ``venv`` (read only).
Optional: HERMES_AGENT_PYTHON overrides the interpreter (default: $HERMES_AGENT_SOURCE/venv/bin/python).
"""
from __future__ import annotations

import hashlib
import shutil
import json
import os
import subprocess
from pathlib import Path

import pytest

from lifecycle_checks import (FORCE_ONLY_FLAGS, INSTALL_MODE, archive_provenance, cache_manifest_digest,
                              check_activation, os_network_probe)

HERE = Path(__file__).resolve().parent
SOURCE_REPO = HERE.parent
PLUGIN = "hermes-notes"
OLD_VERSION = "0.2.2"

GUARD = '''
import os, socket
_log = os.environ.get("NOTES_RELEASE_NETLOG")
_real = socket.socket.connect
_real_ex = socket.socket.connect_ex
def _deny(self, address, _orig):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        with open(_log, "a") as fh:
            fh.write(repr(address) + "\\n")
        raise OSError(101, "network disabled by release harness")
    return _orig(self, address)
socket.socket.connect = lambda self, a: _deny(self, a, _real)
socket.socket.connect_ex = lambda self, a: _deny(self, a, _real_ex)
'''


def _git(*args: str, cwd: Path, env: dict) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def tree_hashes(root: Path, skip: tuple[str, ...] = ()) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_file() and not any(rel == s or rel.startswith(s + "/") for s in skip):
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class Host:
    """One disposable Hermes home driven only through the host's own CLI and loaders."""

    def __init__(self, root: Path, name: str, python: Path, source: Path, guard_dir: Path, netlog: Path):
        self.root = root
        self.home = root / name / "home"
        self.hermes_home = self.home / ".hermes"
        tmp = root / name / "tmp"
        for d in (self.home, tmp):
            d.mkdir(parents=True)
        # The Hermes CLI may provision an isolated runtime during plugin activation.
        # Never share writable package caches with a real profile.
        seed = os.environ.get("NOTES_TEST_UV_CACHE")
        if seed:
            source_cache = Path(seed).resolve(strict=True)
            assert (source_cache / "CACHEDIR.TAG").is_file(), "Expected a trusted uv cache"
            shutil.copytree(source_cache, self.hermes_home / "cache/uv", symlinks=True)
        # Hermes can filter UV_OFFLINE out of the native installer environment.
        # Use the disposable user's uv config too; keep the OS network sandbox.
        config = self.home / '.config' / 'uv'
        config.mkdir(parents=True)
        (config / 'uv.toml').write_text('offline = true\n')
        gitcfg = root / name / "gitconfig"
        gitcfg.write_text("[safe]\n\tdirectory = *\n[protocol]\n\tallow = never\n[protocol \"file\"]\n\tallow = always\n")
        npmrc = root / name / "npmrc"
        npmrc.write_text("offline=true\nignore-scripts=true\naudit=false\nfund=false\n")
        self.python, self.source = python, source
        self.hermes_cli = python.parent / "hermes"
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "200",
            "HOME": str(self.home), "HERMES_HOME": str(self.hermes_home), "TMPDIR": str(tmp),
            "XDG_CONFIG_HOME": str(self.home / ".config"), "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "PYTHONPATH": os.pathsep.join([str(guard_dir), str(source)]),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
            "NOTES_RELEASE_ROOT": str(root), "NOTES_RELEASE_NETLOG": str(netlog),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(gitcfg), "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "file",
            "npm_config_userconfig": str(npmrc), "npm_config_globalconfig": str(npmrc),
            "npm_config_cache": str(root / name / "npm-cache"), "npm_config_offline": "true",
            "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never",
            "npm_config_ignore_scripts": "true", "npm_config_audit": "false",
        }
        self.log = root / name / "commands.log"

    def cli(self, *args: str, ok: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run([str(self.hermes_cli), *args], cwd=self.env["TMPDIR"], env=self.env,
                              capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
        with self.log.open("a") as fh:
            fh.write(f"$ hermes {' '.join(args)}\n[exit {proc.returncode}]\n{proc.stdout[-4000:]}\n{proc.stderr[-4000:]}\n")
        if ok:
            assert proc.returncode == 0, f"hermes {' '.join(args)} failed:\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}"
        return proc

    def force_install(self, origin_url: str, ref: str | None = None) -> subprocess.CompletedProcess:
        """Isolated, non-interactive, force-only install. Not the ordinary install path.

        Fails fast with a cold-activation diagnostic when the CLI exits 0 but leaves the plugin
        disabled. It never retries or overrides that failure.
        """
        args = ("plugins", "install", origin_url, *(("--ref", ref) if ref else ()), *FORCE_ONLY_FLAGS)
        proc = self.cli(*args)
        config = self.hermes_home / "config.yaml"
        try:
            check_activation(PLUGIN, proc.returncode, proc.stdout, proc.stderr,
                             config.read_text() if config.exists() else "")
        except AssertionError as exc:
            with self.log.open("a") as fh:
                fh.write(f"[cold-activation-failure]\n{exc}\n")
            raise
        return proc

    def probe(self, action: str, args: dict | None = None) -> dict:
        """Run one probe action in a brand-new host interpreter (a restart)."""
        proc = subprocess.run([str(self.python), str(HERE / "probe.py"), action, json.dumps(args or {})],
                              cwd=self.env["TMPDIR"], env=self.env, capture_output=True, text=True, timeout=300,
                              stdin=subprocess.DEVNULL)
        with self.log.open("a") as fh:
            fh.write(f"$ probe {action}\n[exit {proc.returncode}]\n{proc.stdout[-4000:]}\n{proc.stderr[-4000:]}\n")
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("PROBE-RESULT ")]
        assert proc.returncode == 0 and lines, f"probe {action} failed:\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}"
        return json.loads(lines[-1][len("PROBE-RESULT "):])

    @property
    def plugin_dir(self) -> Path:
        return self.hermes_home / "plugins" / PLUGIN

    @property
    def store(self) -> Path:
        return self.home / ".hermes" / "hermes-notes"

    def install_metadata(self) -> dict:
        path = self.hermes_home / "plugins" / ".install-metadata.json"
        return json.loads(path.read_text()) if path.exists() else {}


@pytest.fixture(scope="session")
def release_env(tmp_path_factory):
    source = os.environ.get("HERMES_AGENT_SOURCE", "").strip()
    if not source or not (Path(source) / "hermes_cli" / "plugins.py").is_file():
        pytest.fail("set HERMES_AGENT_SOURCE to a Hermes Agent source checkout (read only); refusing to skip")
    source = Path(source).resolve()
    python = Path(os.environ.get("HERMES_AGENT_PYTHON") or source / "venv" / "bin" / "python")
    if not python.is_file() or not (python.parent / "hermes").is_file():
        pytest.fail(f"no host interpreter with a hermes CLI beside it at {python}")
    root = tmp_path_factory.mktemp("release").resolve()
    real_home = Path(os.path.expanduser("~")).resolve()
    assert not str(root).startswith(str(real_home / ".hermes")), "basetemp must not live inside a real Hermes home"
    guard_dir = root / "guard"
    guard_dir.mkdir()
    (guard_dir / "sitecustomize.py").write_text(GUARD)
    netlog = root / "network-attempts.log"
    netlog.write_text("")

    # Disposable origin: a no-hardlink clone of this checkout's HEAD (the reviewed seed tree),
    # plus two synthetic commits so the host has a real older revision to upgrade from / roll back to.
    git_env = {"PATH": os.environ.get("PATH", ""), "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0",
               "GIT_AUTHOR_NAME": "release-harness", "GIT_AUTHOR_EMAIL": "harness@example.invalid",
               "GIT_COMMITTER_NAME": "release-harness", "GIT_COMMITTER_EMAIL": "harness@example.invalid",
               "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
    origin = root / "origin"
    _git("clone", "-q", "--no-hardlinks", "--no-local", f"file://{SOURCE_REPO}", str(origin), cwd=root, env=git_env)
    seed = _git("rev-parse", "HEAD", cwd=origin, env=git_env)
    seed_tree = _git("rev-parse", "HEAD^{tree}", cwd=origin, env=git_env)
    current_version = None
    for rel in ("plugin.yaml", "dashboard/manifest.json"):
        path = origin / rel
        text = path.read_text()
        current_version = current_version or text.split("version", 1)[1].split("\n", 1)[0].strip(' :",')
        path.write_text(text.replace(current_version, OLD_VERSION, 1))
    _git("commit", "-qam", f"synthetic older release {OLD_VERSION} (version strings only)", cwd=origin, env=git_env)
    old = _git("rev-parse", "HEAD", cwd=origin, env=git_env)
    _git("revert", "--no-edit", "HEAD", cwd=origin, env=git_env)
    new = _git("rev-parse", "HEAD", cwd=origin, env=git_env)
    new_tree = _git("rev-parse", "HEAD^{tree}", cwd=origin, env=git_env)
    stamp = source / "install-stamp.json"
    host_version = stamp.read_text() if stamp.is_file() else ""
    seed_cache = os.environ.get("NOTES_TEST_UV_CACHE")
    provenance = {
        "install_mode": INSTALL_MODE,
        "source_head": _git("rev-parse", "HEAD", cwd=SOURCE_REPO, env=git_env),
        "source_tree": _git("rev-parse", "HEAD^{tree}", cwd=SOURCE_REPO, env=git_env),
        "source_worktree_dirty": bool(_git("status", "--porcelain", "--untracked-files=no", cwd=SOURCE_REPO, env=git_env)),
        "installed_tree": new_tree,
        "archive": archive_provenance(os.environ.get("NOTES_RELEASE_ARCHIVE")),
        "uv_cache": cache_manifest_digest(Path(seed_cache).resolve(strict=True)) if seed_cache else {"status": "not provided (cold)"},
        "network": os_network_probe(),
    }
    (root / "provenance.json").write_text(json.dumps(provenance, indent=2))
    if provenance['network']['os_network_denial'] != 'proven':
        pytest.fail('Outbound IP denial not verified. Run in an OS-level network sandbox.')
    env = {
        "root": root, "python": python, "source": source, "guard_dir": guard_dir, "netlog": netlog,
        "origin": origin, "origin_url": f"file://{origin}", "seed": seed, "seed_tree": seed_tree,
        "old": old, "new": new, "new_tree": new_tree, "current_version": current_version,
        "source_repo_head": _git("rev-parse", "HEAD", cwd=SOURCE_REPO, env=git_env),
        "host_stamp": json.loads(host_version) if host_version.strip().startswith("{") else None,
        "provenance": provenance,
    }
    yield env
    (root / "summary.json").write_text(json.dumps({k: v if k == "provenance" else str(v) for k, v in env.items()}, indent=2))


@pytest.fixture(scope="session")
def make_host(release_env):
    def build(name: str) -> Host:
        e = release_env
        return Host(e["root"], name, e["python"], e["source"], e["guard_dir"], e["netlog"])
    return build
