# Release lifecycle harness (tests_release)

Offline, disposable lifecycle check for the `hermes-notes` plugin against a real Hermes Agent host:
clean install and discovery, tool registration, seeded upgrade, restart persistence, rollback,
uninstall (data kept), and reinstall.

## Run

Run in an OS-level network sandbox that denies outbound IP traffic to child
processes, not just Python. The Python socket guard cannot observe native
package managers. A compatible Hermes runtime dependency cache may be
needed for activation. Set `NOTES_TEST_UV_CACHE` to an isolated, trusted,
fully populated uv test cache if needed; it is copied, not distributed.
Never point it at a personal profile. An incomplete cache is a blocker.
A successful installation with `--force` in these disposable homes is not
approval to bypass an installation warning in a real profile.

## Force-only isolated installs vs the ordinary install

Every install in `test_lifecycle.py` goes through `Host.force_install`, which always passes
`--force --enable --yes-deps` non-interactively in a disposable home. That path is test-only and is
labelled `isolated-noninteractive-force-only (not an ordinary install)` in `provenance.json`. It says
nothing about the ordinary user install. Interactive terminals may offer a confirmation; non-interactive installs can be refused.

## Cold activation fails fast

`hermes plugins install … --enable` can exit 0 while Python dependency activation fails, which
leaves the plugin installed but not in `plugins.enabled` (for example a cold or incomplete uv cache
under an offline sandbox). Right after each install, `force_install` checks `config.yaml` and fails
with `COLD ACTIVATION FAILURE`, quoting the CLI's dependency and failure lines. The diagnostic is
also appended to that host's `commands.log`. The harness never retries, runs `plugins enable` or
adds override flags. Treat the failure as a blocker.

## Receipt provenance

`<basetemp>/release0/provenance.json` is written before any install, and copied into `summary.json`:

- `source_head`, `source_tree` and `source_worktree_dirty` for this checkout, plus `installed_tree`.
- `archive`: the sha256 and file name of `NOTES_RELEASE_ARCHIVE`, if set. Otherwise `not provided`.
- `uv_cache`: a sha256 manifest digest and entry count of `NOTES_TEST_UV_CACHE`, if set. Otherwise
  `not provided (cold)`.
- `network`: one TCP connect to `192.0.2.1:9` (RFC 5737 TEST-NET-1, no real service) from a child
  interpreter run with `-I -S`, so the sitecustomize guard is not loaded. Only EPERM/EACCES is
  recorded as `proven` OS denial. Timeouts or unreachable errors are `not_proven`, meaning that
  the lifecycle run stops before installation. Run inside an outbound-IP-denying sandbox.

Unit checks for these helpers (no host, CLI or network):

```sh
python -m pytest tests_release/test_lifecycle_checks.py -p no:cacheprovider -q
```

The system `python3` usually has no pytest, so run it with the host's own interpreter. It only
reads the Hermes checkout:

```sh
export HERMES_AGENT_SOURCE=/path/to/hermes-agent        # source checkout with venv/ (read only)
export TMPDIR="$PWD/.work/tmp"; mkdir -p "$TMPDIR"
"$HERMES_AGENT_SOURCE/venv/bin/python" -m pytest tests_release -p no:cacheprovider \
    --basetemp="$PWD/.work/basetemp" -x -q -rA
```

`python3 -m pytest tests_release` gives the same result when that `python3` has pytest and the
`HERMES_AGENT_SOURCE` points at a host checkout. Without `HERMES_AGENT_SOURCE` the session fails
instead of skipping. `HERMES_AGENT_PYTHON` overrides the interpreter. The `hermes` CLI must sit
beside it.

## What it really uses

- The plugin source is a `--no-hardlinks --no-local` `file://` clone of this checkout's `HEAD`.
  Two synthetic commits are added on top of it: an "older" `0.2.2` that changes only the version
  strings, and a revert back to the exact seed tree. Only `HEAD` is installed; uncommitted edits
  are not.
- The host CLI runs install, `--ref` pin moves, update refusal, remove and list:
  `hermes plugins install file://… [--ref SHA] --force --enable --yes-deps`, `hermes plugins remove`.
- Hermes's own `PluginManager.discover_and_load` and tool registry load the plugin, in a new
  interpreter for each probe. Each probe is therefore a real restart.
- The dashboard API is mounted with the host's own `_mount_one_plugin_api` on a scratch FastAPI
  app. The live, authenticated dashboard server is not started.

## Isolation

`HOME`, `HERMES_HOME`, `TMPDIR`, XDG dirs, git and npm config all live under the pytest basetemp.
A `sitecustomize` guard refuses and logs every AF_INET/AF_INET6 connect in host interpreters, and
the final test asserts that log is empty. Git may only use the `file` protocol. npm is set to
offline with scripts off. Native network isolation must be provided externally. The probe exits if `HOME` or `HERMES_HOME` resolves outside the
disposable root.

## Not covered

- The Hermes Desktop (Electron) UI.
- The live dashboard server and its auth.
- An LLM-driven tool call.
- Execution of the `pre_llm_call` hook. The hook is only counted.
- Node dependency install. The host skips it.
- Interrupted-edit and crash recovery.
- A real earlier release with a different store schema.
- Windows.
