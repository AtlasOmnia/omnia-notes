# Contributing to Omnia Notes

Thank you for helping. This page covers how the project is laid out, how to run
the tests, and what a change needs before it can be merged.

## Ground rules

- **Never use real notes.** Tests, examples, screenshots and bug reports use
  made-up content only. Don't commit notebook folders, logs, chat exports, tokens
  or paths from your own computer.
- **Keep existing notebooks working.** The plugin name `hermes-notes`, the tool
  names, the API routes and the notebook folder layout are what existing users'
  data and other clients rely on. Changing them needs a migration and a changelog
  entry.
- **Keep the safety rules.** The assistant must not delete notes permanently,
  read or change locked notes, or delete without a preview and a later "yes".
  Locked-note text is encrypted only in Hermes Desktop; the backend must never
  receive the password or the plain text of a locked note.
- **Omnia Inbox is optional.** Omnia Notes must work, and show no Inbox controls
  or warnings that don't apply, when Omnia Inbox is not installed. Changes to the
  Notes–Inbox routes follow [the Inbox contract](docs/NOTES-INBOX-CONTRACT.md).

## Layout

| Path | What it is |
|---|---|
| `plugin.yaml`, `__init__.py` | Plugin manifest and entry point that registers the assistant tools and hook. |
| `notes_core.py` | Storage, folders and note edits, shared by the backend and the tools. |
| `notes_markdown.py` | Conversion between note HTML and Markdown. |
| `tools.py`, `capture.py`, `chat_capture.py`, `reminders.py`, `confirm_delete.py` | Assistant tools. |
| `notes_refs.py`, `inbox_link.py` | Optional Omnia Inbox integration. |
| `pdf_pages.py` | PDF page rendering with Poppler. |
| `dashboard/` | Backend web routes (`plugin_api.py`) and their manifest. |
| `desktop/plugin.js` | The Notes page in Hermes Desktop. |
| `tests/`, `dashboard/test_*.py` | Python unit tests. |
| `tests_integration/` | Python tests for the Inbox integration, using synthetic stores. |
| `harness/`, `desktop/plugin.test.mjs` | Tests for the Notes page. |
| `docs/` | Technical reference. |

## Running the tests

Run every command from the repository root. Point tests at temporary folders;
the tests create their own synthetic notebooks.

### Python

The backend tests need Python 3 with `pytest`, `fastapi` and `httpx`, as in a
Hermes environment.

```sh
PYTHONPATH="$PWD" python3 -m pytest -q -p no:cacheprovider tests dashboard
```

`PYTHONPATH` must point at the repository root, or the `dashboard/` tests fail to
collect.

The Omnia Inbox integration tests also need a copy of the separate Omnia Inbox
source. Set `OMNIA_INBOX_SOURCE` to that folder; without it these tests stop with
an error asking for it.

```sh
# Use the Hermes checkout first: its tools package must not be shadowed by tools.py.
# Set HERMES_AGENT_SOURCE and INBOX_CHECKOUT to the respective absolute source paths.
export NOTES_CHECKOUT="$PWD"
(cd .. && OMNIA_INBOX_SOURCE="${INBOX_CHECKOUT:?set the Inbox checkout path}" \
  PYTHONPATH="${HERMES_AGENT_SOURCE:?set the Hermes checkout path}:$NOTES_CHECKOUT" \
  python3 -m pytest --import-mode=importlib -q -p no:cacheprovider "$NOTES_CHECKOUT/tests_integration")
```

### Notes page

The Notes page tests run on Node.js. The development packages are listed in
`harness/package.json`, not at the plugin root, so a Hermes plugin install does not
offer to install them. Install them without running install scripts, then run the tests:

```sh
npm --prefix harness ci --ignore-scripts
npm --prefix harness test
```

`npm --prefix harness test` runs `harness/run.sh`, which uses `harness/node_modules` by default. To use
packages installed somewhere else, set `NOTES_TEST_DEPS` to that `node_modules`
folder. The browser checks are separate. Set `NOTES_CHROME` to a local Chrome
executable or provision Chromium through Playwright. From the project root run
`node harness/standalone-browser.mjs` for fictional-data screenshots and
`node harness/browser.mjs --check` for interaction tests. See also the
[disposable installation checks](tests_release/README.md).

`node harness/voice-browser.mjs` checks the Record menu with a simulated microphone
and transcription service. It never uses a real one.

Two more browser checks use Hermes Desktop's own compiled styles. Set
`HERMES_DESKTOP` to the `apps/desktop` folder of a built Hermes checkout, and set
`NOTES_TEST_DEPS` and `NOTES_CHROME`:

- `DROPDOWN_OUT=<folder> node harness/dropdown-browser.mjs` checks that every menu
  and dialog is solid, readable and on-screen in every built-in theme.
- `FULL_OUT=<folder> NOTES_API=<address> node harness/full-browser.mjs` uses the
  page end to end against the real backend. `FULL_OUT` must contain sample files
  named `img.png`, `doc.pdf` and `plain.txt`. Start the backend first, from outside
  the repository, with `harness/live-backend.py <scratch folder> <plugin folder> <port>`.
  It needs `OMNIA_INBOX_SOURCE` and the Hermes checkout on `PYTHONPATH`, as above.
  Without `OMNIA_INBOX_SOURCE` it serves Notes alone and the report test is skipped;
  use that on Windows.

## License

First-party contributions are covered by the [Apache License 2.0](LICENSE). Only submit work you have the right to contribute. Identify third-party sources and preserve their notices.

## Making a change

1. Keep the change focused on one problem.
2. Add or update a test that fails before your change and passes after it.
3. Run the Python and Notes page tests.
4. Run `git diff --check` to catch whitespace errors.
5. Add a line to [CHANGELOG.md](CHANGELOG.md) under **Unreleased** in plain words:
   what changes for the person using the notebook.
6. Update [README.md](README.md) or [SECURITY.md](SECURITY.md) if you change what
   users can do, what is stored, or what is sent anywhere.

## Writing style

Docs, messages in the app and tool descriptions use short, plain sentences. Say
what happened and what the person can do next. Don't promise anything the code
doesn't do, and say clearly when something is not tested.

## Security problems

Don't open a public issue for a security problem. See [SECURITY.md](SECURITY.md).
