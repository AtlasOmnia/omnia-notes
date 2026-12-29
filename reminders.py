"""hermes_notes_send_checklist: send a note's open checklist items to Todoist or Apple Reminders.

* The destination is always explicit (no default); the tool description tells
  the model to ask the user each time unless they named one in the request.
* Todoist: REST API v1 (``POST /tasks``) with the same token the todoist-lookup
  plugin uses (TODOIST_API_KEY / TODOIST_API_TOKEN), resolved for the active
  profile only. A request Hermes has bound to a profile reads that profile's
  secrets (the host's scoped resolver, else its .env) and never the launch
  process environment; a multiplexed or secret-scoped request goes through the
  host's ``get_secret``; otherwise the environment, then the active Hermes
  home's .env. Any scoping error fails closed. The token is never returned,
  logged, or included in errors. Todoist Desk picks the tasks up on its next sync.
* Apple Reminders: ``remindctl add <title> [--list L] [--due D] --no-input``
  (list-form argv, never a shell), the CLI the mac-reminders plugin reads with.
* The target list is validated once before anything is sent.
* A sent-ledger (``<store>/.sent/checklist.json``, 30-day expiry, own lock)
  skips items already sent to the same destination/list unless ``resend``.
  Network and CLI calls never run under the notes-store lock, so a slow
  service can't stall the notebook; only the optional check-off does.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from . import notes_core as core
from .tools import _ROUTE, _str_arg

MAX_ITEMS = 50
TIMEOUT_S = 10
LEDGER_TTL_S = 30 * 86400
LEDGER_MAX = 5000
API_BASE = "https://api.todoist.com/api/v1"
_TOKEN_KEYS = ("TODOIST_API_KEY", "TODOIST_API_TOKEN")
_HOMEBREW_REMINDCTL = "/opt/homebrew/bin/remindctl"


# ---------------------------------------------------------------- parsing --

class _OpenItems(HTMLParser):
    """Top-level <li data-checked="false"> items of every hn-checklist, with the
    character offset of each item's start tag (for checking it off later)."""

    def __init__(self, markup: str) -> None:
        super().__init__(convert_charrefs=True)
        self._line_starts = [0]
        for i, ch in enumerate(markup):
            if ch == "\n":
                self._line_starts.append(i + 1)
        self.items: list[dict] = []
        self._stack: list[str] = []      # open tags: 'check' (checklist ul), 'list', 'li', 'item'
        self._current: dict | None = None
        self._nested = 0                 # depth of lists nested inside the current item

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._line_starts[line - 1] + col

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("ul", "ol"):
            if self._current is not None:
                self._nested += 1
                self._stack.append("list")
            elif tag == "ul" and "hn-checklist" in a.get("class", "").split() and (not self._stack or self._stack[-1] != "check"):
                self._stack.append("check")
            else:
                self._stack.append("list")
        elif tag == "li":
            if self._current is None and self._stack and self._stack[-1] == "check":
                self._current = {"checked": a.get("data-checked") == "true", "offset": self._offset(), "parts": []}
                self._stack.append("item")
            else:
                self._stack.append("li")

    def handle_endtag(self, tag):
        if tag in ("ul", "ol"):
            while self._stack and self._stack[-1] in ("li",):
                self._stack.pop()
            if self._stack and self._stack[-1] in ("list", "check"):
                if self._stack.pop() == "list" and self._current is not None and self._nested:
                    self._nested -= 1
        elif tag == "li":
            if self._stack and self._stack[-1] == "li":
                self._stack.pop()
            elif self._stack and self._stack[-1] == "item" and self._current is not None:
                self._stack.pop()
                text = " ".join("".join(self._current["parts"]).split())
                if text and not self._current["checked"]:
                    self.items.append({"text": text, "offset": self._current["offset"]})
                self._current = None
                self._nested = 0

    def handle_data(self, data):
        if self._current is not None and not self._nested:
            self._current["parts"].append(data)


def open_items(markup: str) -> list[dict]:
    parser = _OpenItems(markup or "")
    try:
        parser.feed(markup or "")
        parser.close()
    except Exception:
        pass
    return parser.items


def parse_items(markup: str) -> list[str]:
    return [i["text"] for i in open_items(markup)]


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def check_off(markup: str, texts: list[str]) -> tuple[str, int]:
    """Mark the first open item matching each text as checked. Returns (markup, count)."""
    wanted = [_norm(t) for t in texts]
    targets = []
    for item in open_items(markup):
        key = _norm(item["text"])
        if key in wanted:
            wanted.remove(key)
            targets.append(item["offset"])
    for offset in sorted(targets, reverse=True):
        end = markup.find(">", offset)
        tag = markup[offset:end + 1]
        markup = markup[:offset] + tag.replace('data-checked="false"', 'data-checked="true"', 1) + markup[end + 1:]
    return markup, len(targets)


# ------------------------------------------------------------ destinations --

class SendError(Exception):
    """A sanitized, user-presentable failure (never contains credentials)."""


# Raised (as a SendError) whenever profile scoping is required but can't be established;
# deliberately names no path, profile or key value.
_SCOPE_FAILED = "Todoist wasn't contacted: this profile's API key couldn't be looked up safely"


def _scope_failed() -> SendError:
    return SendError(_SCOPE_FAILED)


def _host_constants():
    try:
        import hermes_constants
    except ImportError:
        return None
    return hermes_constants


def _host_secret_scope():
    """The host's profile-scoped secret resolver (``agent.secret_scope``), or None when this
    process has none (standalone use, or a Hermes without it). A resolver that exists but
    fails to import is an error, not an absence: fail closed."""
    import importlib
    try:
        return importlib.import_module("agent.secret_scope")
    except ModuleNotFoundError as exc:
        if exc.name in ("agent", "agent.secret_scope"):
            return None
        raise _scope_failed() from None
    except Exception:
        raise _scope_failed() from None


def _profile_override() -> str | None:
    """The host's context-local profile home (set when a request is bound to a profile), if any."""
    getter = getattr(_host_constants(), "get_hermes_home_override", None)
    if getter is None:
        return None
    try:
        return getter() or None
    except Exception:
        raise _scope_failed() from None


def _active_home() -> Path:
    """The active Hermes home when no profile is bound: the host's ``get_hermes_home`` when
    available (HERMES_HOME, else the platform default incl. HERMES_DATA_DIR_SUFFIX), else the
    same rule computed here."""
    getter = getattr(_host_constants(), "get_hermes_home", None)
    if getter is not None:
        try:
            return Path(getter())
        except Exception:
            raise _scope_failed() from None
    home = os.environ.get("HERMES_HOME", "").strip()
    if home:
        return Path(os.path.expanduser(os.path.expandvars(home)))
    suffix = os.environ.get("HERMES_DATA_DIR_SUFFIX", "")
    if core.WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(local) if local else Path.home() / "AppData" / "Local") / ("hermes" + suffix)
    return Path.home() / (".hermes" + suffix)


def _env_files() -> list[Path]:
    """The single .env file of the active profile; never another profile's.

    A bound profile (host override) selects that profile's ``.env`` only; otherwise the
    active Hermes home's (HERMES_HOME, else the default profile's). No cross-profile fallback.
    """
    override = _profile_override()
    if override:
        return [Path(override) / ".env"]  # bound homes are literal, as in the host
    return [_active_home() / ".env"]


def _first_token(lookup: Callable[[str], Any]) -> str | None:
    for key in _TOKEN_KEYS:
        value = lookup(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _env_file_token(path: Path) -> str | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for key in _TOKEN_KEYS:
        for line in lines:
            s = line.strip()
            if s.startswith("export "):
                s = s[7:].strip()
            if s.startswith(key + "="):
                value = s[len(key) + 1:].strip().strip("\"'")
                if value:
                    return value
    return None


def _todoist_token() -> str | None:
    """The active profile's Todoist token, or None when that profile has none.

    * Bound profile (host override): only that profile's own secrets -- the host's
      ``override_home_secret`` (its .env plus secret sources) when available, else its
      ``.env``. Never ``os.environ``: in a process launched from another profile that holds
      the launch profile's .env, even where the host's ``get_secret`` would fall back to it.
    * Multiplexing or a bound secret scope (no override): the host's ``get_secret`` decides,
      with no further fallback; an unscoped multiplexed read raises and fails closed.
    * Otherwise (single profile): the environment, then the active home's ``.env``.

    Any error while establishing the scope raises SendError (fail closed), never a fallback.
    """
    override = _profile_override()
    scope = _host_secret_scope()
    if override:
        reader = getattr(scope, "override_home_secret", None)
        if reader is not None:
            try:
                return _first_token(reader)
            except Exception:
                raise _scope_failed() from None
        return _env_file_token(Path(override) / ".env")
    if scope is not None:
        try:
            scoped = bool(scope.is_multiplex_active()) or scope.current_secret_scope() is not None
            value = _first_token(scope.get_secret)
        except Exception:  # incl. UnscopedSecretError: never fall back to os.environ
            raise _scope_failed() from None
        if value or scoped:
            return value
    else:
        value = _first_token(os.environ.get)
        if value:
            return value
    return _env_file_token(_active_home() / ".env")


def todoist_http(method: str, path: str, body: dict | None = None, query: str = "") -> Any:
    token = _todoist_token()
    if not token:
        raise SendError("Todoist isn't set up (no TODOIST_API_KEY in the environment or this profile's .env)")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        API_BASE + path + (("?" + query) if query else ""), data=data, method=method,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SendError(f"Todoist rejected the API key (HTTP {exc.code})") from None
        raise SendError(f"Todoist request failed (HTTP {exc.code})") from None
    except (TimeoutError, OSError, ValueError):
        raise SendError("couldn't reach Todoist") from None


class Todoist:
    def __init__(self, http: Callable = todoist_http) -> None:
        self.http = http

    def projects(self) -> list[dict]:
        out, cursor = [], None
        for _ in range(10):
            data = self.http("GET", "/projects", None, ("cursor=" + cursor) if cursor else "")
            results = data.get("results", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            out.extend(p for p in results if isinstance(p, dict))
            cursor = data.get("next_cursor") if isinstance(data, dict) else None
            if not cursor:
                break
        return out

    def resolve(self, name: str | None) -> tuple[str, str]:
        projects = self.projects()
        if name:
            hits = [p for p in projects if _norm(str(p.get("name", ""))) == _norm(name)]
            if len(hits) != 1:
                names = sorted({str(p.get("name", "")) for p in projects})
                raise SendError(f"Todoist project '{name}' not found; available: " + (", ".join(names) or "none"))
            return str(hits[0]["id"]), str(hits[0].get("name"))
        inbox = [p for p in projects if p.get("is_inbox_project") or p.get("inbox_project")]
        if not inbox:
            raise SendError("couldn't find the Todoist Inbox; name a project")
        return str(inbox[0]["id"]), str(inbox[0].get("name") or "Inbox")

    def add(self, list_id: str, text: str, due: str | None) -> None:
        body = {"content": text, "project_id": list_id}
        if due:
            body["due_string"] = due
        self.http("POST", "/tasks", body)


def _remindctl() -> str:
    found = shutil.which("remindctl")
    if found:
        return found
    if os.path.isfile(_HOMEBREW_REMINDCTL) and os.access(_HOMEBREW_REMINDCTL, os.X_OK):
        return _HOMEBREW_REMINDCTL
    if sys.platform != "darwin":
        raise SendError("Apple Reminders needs Hermes running on a Mac; use Todoist instead")
    raise SendError("Apple Reminders isn't available (remindctl not installed)")


def run_remindctl(argv: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([_remindctl(), *argv], capture_output=True, text=True, timeout=TIMEOUT_S,
                              stdin=subprocess.DEVNULL, shell=False, check=False)
    except subprocess.TimeoutExpired:
        raise SendError("Apple Reminders didn't respond in time") from None
    except OSError:
        raise SendError("couldn't run remindctl") from None


class AppleReminders:
    def __init__(self, run: Callable = run_remindctl) -> None:
        self.run = run

    def lists(self) -> list[str]:
        res = self.run(["list", "--json", "--no-input"])
        if res.returncode:
            raise SendError("couldn't read Apple Reminders lists (is Reminders access allowed?)")
        try:
            data = json.loads(res.stdout or "[]")
        except ValueError:
            raise SendError("unexpected output from remindctl") from None
        rows = data if isinstance(data, list) else data.get("lists", []) if isinstance(data, dict) else []
        return [str(r.get("title") or r.get("name")) for r in rows if isinstance(r, dict) and (r.get("title") or r.get("name"))]

    def resolve(self, name: str | None) -> tuple[str | None, str]:
        if not name:
            return None, "default list"
        names = self.lists()
        hits = [n for n in names if _norm(n) == _norm(name)]
        if len(hits) != 1:
            raise SendError(f"Apple Reminders list '{name}' not found; available: " + (", ".join(sorted(names)) or "none"))
        return hits[0], hits[0]

    def add(self, list_id: str | None, text: str, due: str | None) -> None:
        argv = ["add", "--title", text]
        if list_id:
            argv += ["--list", list_id]
        if due:
            argv += ["--due", due]
        argv.append("--no-input")
        res = self.run(argv)
        if res.returncode:
            raise SendError("remindctl couldn't add the reminder")


# ---------------------------------------------------------------- ledger --

def _ledger_path() -> Path:
    d = core.store_dir() / ".sent"
    d.mkdir(parents=True, exist_ok=True)
    return d / "checklist.json"


@contextlib.contextmanager
def _ledger():
    path = _ledger_path()
    fd = os.open(str(path.with_suffix(".lock")), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        core.lock_fd(fd)
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            entries = entries if isinstance(entries, list) else []
        except (OSError, ValueError):
            entries = []
        now = time.time()
        entries = [e for e in entries if isinstance(e, dict) and now - float(e.get("at", 0)) < LEDGER_TTL_S]
        box = {"entries": entries}
        yield box
        core.atomic_write(path, box["entries"][-LEDGER_MAX:])
    finally:
        os.close(fd)  # also releases the lock


# ------------------------------------------------------------------ tool --

DESTINATIONS = {"todoist": Todoist, "apple_reminders": AppleReminders}


def hermes_notes_send_checklist(args: dict, *, destinations: dict | None = None, **_: Any) -> str:
    try:
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
        note_id = core.check_id(_str_arg(args, "id", 64) or "")
        dest = args.get("destination")
        if dest not in DESTINATIONS:
            raise ValueError("destination must be 'todoist' or 'apple_reminders'; ask the user which one")
        list_name = _str_arg(args, "list", 200) or None
        due = _str_arg(args, "due", 120) or None
        chosen = args.get("items")
        if chosen is not None and (not isinstance(chosen, list) or not all(isinstance(x, str) and x.strip() for x in chosen)):
            raise ValueError("items must be an array of item texts")
        note = core.load_note(note_id)
        if note is None:
            raise ValueError("note not found")
        if note.get("locked"):
            raise ValueError("this note is locked; open it in the Notes app instead")
        if note.get("deleted_at"):
            raise ValueError("this note is in Recently Deleted")
        available = parse_items(note.get("html", ""))
        if chosen is None:
            selected = available
        else:
            by_key = {_norm(t): t for t in available}
            missing = [t for t in chosen if _norm(t) not in by_key]
            if missing:
                raise ValueError("not open checklist items in this note: " + "; ".join(missing[:10]))
            selected = list(dict.fromkeys(by_key[_norm(t)] for t in chosen))
        if not selected:
            return json.dumps({"error": "this note has no unchecked checklist items"})
        if len(selected) > MAX_ITEMS:
            raise ValueError(f"at most {MAX_ITEMS} items per call")

        service = (destinations or DESTINATIONS)[dest]()
        target_id, target_name = service.resolve(list_name)   # validated once, before sending
        sent, skipped, failed = [], [], []
        with _ledger() as ledger:
            done = {tuple(e.get("key", [])) for e in ledger["entries"]}
            for text in selected:
                key = (note_id, dest, _norm(target_name), _norm(text))
                if key in done and not args.get("resend"):
                    skipped.append(text)
                    continue
                try:
                    service.add(target_id, text, due)
                except SendError as exc:
                    failed.append({"item": text, "error": str(exc)})
                    continue
                except Exception:
                    failed.append({"item": text, "error": "the request failed"})
                    continue
                sent.append(text)
                ledger["entries"].append({"key": list(key), "at": time.time()})

        marked = 0
        if args.get("mark_checked") and sent:
            with core.locked():
                current = core.load_note(note_id)
                if current and not current.get("locked") and not current.get("deleted_at"):
                    markup, marked = check_off(current.get("html", ""), sent)
                    if marked:
                        core.update_note(note_id, {"html": markup, "base_rev": current.get("rev")}, keep_snapshot=True)
        return json.dumps({
            "destination": dest, "list": target_name, "sent": sent,
            "skipped_already_sent": skipped, "failed": failed, "checked_off_in_note": marked,
        }, ensure_ascii=False)
    except SendError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False)
    except (ValueError, core.NotesError) as exc:
        return json.dumps({"error": str(exc)[:300]}, ensure_ascii=False)


SCHEMAS = {
    "hermes_notes_send_checklist": {
        "name": "hermes_notes_send_checklist",
        "description": (
            "Send an Omnia Notes note's unchecked checklist items to Todoist or Apple Reminders as tasks. "
            "ALWAYS ask the user which destination (Todoist or Apple Reminders) unless they named it in this "
            "request; never pick one yourself. Optional list = Todoist project or Reminders list name (default: "
            "Todoist Inbox / default Reminders list); items = only these item texts (default: all unchecked); "
            "due = natural-language due date; mark_checked = tick the sent items off in the note. Items already "
            "sent to the same place are skipped unless resend=true. " + _ROUTE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Note id (from hermes_notes_search)."},
                "destination": {"type": "string", "enum": ["todoist", "apple_reminders"]},
                "list": {"type": "string"},
                "items": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_ITEMS},
                "due": {"type": "string"},
                "mark_checked": {"type": "boolean"},
                "resend": {"type": "boolean"},
            },
            "required": ["id", "destination"],
            "additionalProperties": False,
        },
    }
}
HANDLERS = {"hermes_notes_send_checklist": hermes_notes_send_checklist}
