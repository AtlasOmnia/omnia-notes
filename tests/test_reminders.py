"""Tests for reminders.py (hermes_notes_send_checklist). Fakes only: no real Todoist
task or Apple Reminder is ever created."""
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
NOTE = ('<div>Groceries</div><ul class="hn-checklist">'
        '<li data-checked="false">milk &amp; eggs</li>'
        '<li data-checked="true">bread</li>'
        '<li data-checked="false">fruit<ul><li>apples</li><li>pears</li></ul></li>'
        '<li data-checked="false">  coffee\n beans </li></ul>'
        '<ul><li>plain bullet</li></ul>'
        '<ul class="hn-checklist"><li data-checked="false">soap</li></ul>')


def load():
    name = "hermes_notes_pkg"
    for mod in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[mod]
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[name] = pkg
    spec.loader.exec_module(pkg)
    return importlib.import_module(name + ".notes_core"), importlib.import_module(name + ".reminders")


class FakeService:
    calls = []
    lists = {"inbox": ("p-inbox", "Inbox"), "personal": ("p-1", "Personal")}
    fail_on = set()

    def resolve(self, name):
        if name is None:
            return self.lists["inbox"]
        hit = self.lists.get(name.casefold())
        if not hit:
            raise self.mod.SendError(f"list '{name}' not found; available: Inbox, Personal")
        return hit

    def add(self, list_id, text, due):
        if text in self.fail_on:
            raise self.mod.SendError("remindctl couldn't add the reminder")
        FakeService.calls.append((list_id, text, due))


class RemindersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = self.tmp.name
        # Standalone semantics even under a Hermes venv: never import the installed host's
        # constants or secret resolver (they would resolve the real account's Hermes home).
        self.saved_modules = {m: sys.modules.get(m, ImportError) for m in ("hermes_constants", "agent.secret_scope")}
        sys.modules["hermes_constants"] = None
        sys.modules["agent.secret_scope"] = None
        self.core, self.mod = load()
        FakeService.calls = []
        FakeService.fail_on = set()
        FakeService.mod = self.mod
        self.note = self.core.create_note(None, NOTE)

    def tearDown(self):
        for m, saved in self.saved_modules.items():
            if saved is ImportError:
                sys.modules.pop(m, None)
            else:
                sys.modules[m] = saved
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def send(self, **args):
        args.setdefault("id", self.note["id"])
        args.setdefault("destination", "todoist")
        dests = {"todoist": FakeService, "apple_reminders": FakeService}
        return json.loads(self.mod.hermes_notes_send_checklist(args, destinations=dests))

    def test_parse_open_top_level_items_only(self):
        self.assertEqual(self.mod.parse_items(NOTE), ["milk & eggs", "fruit", "coffee beans", "soap"])
        self.assertEqual(self.mod.parse_items("<div>none</div>"), [])

    def test_check_off_marks_exact_items_and_keeps_nested(self):
        markup, n = self.mod.check_off(NOTE, ["FRUIT", "soap", "not there"])
        self.assertEqual(n, 2)
        self.assertEqual(self.mod.parse_items(markup), ["milk & eggs", "coffee beans"])
        self.assertIn('<li data-checked="true">fruit<ul><li>apples</li>', markup)
        self.assertIn('<ul><li>plain bullet</li></ul>', markup)

    def test_destination_is_required(self):
        out = json.loads(self.mod.hermes_notes_send_checklist({"id": self.note["id"]}))
        self.assertIn("ask the user", out["error"])
        self.assertIn("ask the user", self.send(destination="email")["error"])
        self.assertEqual(self.mod.SCHEMAS["hermes_notes_send_checklist"]["parameters"]["required"], ["id", "destination"])
        self.assertIn("ALWAYS ask the user", self.mod.SCHEMAS["hermes_notes_send_checklist"]["description"])

    def test_send_all_then_skip_then_resend(self):
        r = self.send(list="personal", due="tomorrow")
        self.assertEqual(r["sent"], ["milk & eggs", "fruit", "coffee beans", "soap"])
        self.assertEqual(r["list"], "Personal")
        self.assertTrue(all(c == ("p-1", c[1], "tomorrow") for c in FakeService.calls))
        again = self.send(list="Personal")
        self.assertEqual((again["sent"], len(again["skipped_already_sent"])), ([], 4))
        other = self.send()  # Inbox is a different target
        self.assertEqual(len(other["sent"]), 4)
        forced = self.send(list="personal", resend=True, items=["soap"])
        self.assertEqual(forced["sent"], ["soap"])

    def test_unknown_list_fails_once_before_sending(self):
        r = self.send(list="Errands")
        self.assertIn("available: Inbox, Personal", r["error"])
        self.assertEqual(FakeService.calls, [])

    def test_partial_failure_reported_and_not_ledgered(self):
        FakeService.fail_on = {"fruit"}
        r = self.send()
        self.assertEqual(r["failed"], [{"item": "fruit", "error": "remindctl couldn't add the reminder"}])
        self.assertEqual(len(r["sent"]), 3)
        FakeService.fail_on = set()
        retry = self.send()
        self.assertEqual(retry["sent"], ["fruit"])

    def test_items_selection_and_validation(self):
        r = self.send(items=["Coffee   Beans", "coffee beans"])
        self.assertEqual(r["sent"], ["coffee beans"])
        self.assertIn("not open checklist items", self.send(items=["bread"])["error"])
        self.assertIn("items must", self.send(items="milk")["error"])
        empty = self.core.create_note(None, "<div>no list</div>")
        self.assertIn("no unchecked", self.send(id=empty["id"])["error"])

    def test_mark_checked_snapshots_and_ticks_only_sent(self):
        FakeService.fail_on = {"soap"}
        r = self.send(mark_checked=True)
        self.assertEqual(r["checked_off_in_note"], 3)
        note = self.core.load_note(self.note["id"])
        self.assertEqual(self.mod.parse_items(note["html"]), ["soap"])
        self.assertEqual(len(self.core.history(self.note["id"])), 1)

    def test_locked_and_trashed_refused(self):
        n = self.core.load_note(self.note["id"])
        n["locked"] = True
        self.core.save_note(n)
        self.assertIn("locked", self.send()["error"])
        n.update(locked=False, deleted_at=self.core.now())
        self.core.save_note(n)
        self.assertIn("Recently Deleted", self.send()["error"])
        self.assertEqual(FakeService.calls, [])

    def test_apple_reminders_uses_list_form_argv_and_title_key(self):
        runs = []

        def run(argv):
            runs.append(argv)
            if argv[0] == "list":
                return SimpleNamespace(returncode=0, stdout=json.dumps([{"id": "1", "title": "Groceries"}, {"id": "2", "title": "Home"}]))
            return SimpleNamespace(returncode=0, stdout="{}")

        svc = self.mod.AppleReminders(run)
        self.assertEqual(svc.resolve("groceries"), ("Groceries", "Groceries"))
        svc.add("Groceries", "milk; rm -rf /", "tomorrow")
        self.assertEqual(runs[-1], ["add", "--title", "milk; rm -rf /", "--list", "Groceries", "--due", "tomorrow", "--no-input"])
        with self.assertRaises(self.mod.SendError) as e:
            svc.resolve("Errands")
        self.assertIn("Groceries, Home", str(e.exception))
        self.assertEqual(svc.resolve(None), (None, "default list"))
        failing = self.mod.AppleReminders(lambda argv: SimpleNamespace(returncode=1, stdout=""))
        with self.assertRaises(self.mod.SendError):
            failing.add(None, "x", None)

    def test_todoist_inbox_pagination_and_token_never_leaks(self):
        pages = {"": {"results": [{"id": "9", "name": "Work"}], "next_cursor": "c2"},
                 "cursor=c2": {"results": [{"id": "1", "name": "Inbox", "is_inbox_project": True}], "next_cursor": None}}
        posts = []

        def http(method, path, body=None, query=""):
            if method == "GET":
                return pages[query]
            posts.append((path, body))
            return {}

        t = self.mod.Todoist(http)
        self.assertEqual(t.resolve(None), ("1", "Inbox"))
        self.assertEqual(t.resolve("work"), ("9", "Work"))
        t.add("9", "call", "friday")
        self.assertEqual(posts, [("/tasks", {"content": "call", "project_id": "9", "due_string": "friday"})])
        # Real HTTP path with a fake failing urlopen: the token must not appear in errors.
        os.environ["TODOIST_API_KEY"] = "SECRET-SENTINEL-123"
        real = self.mod.urllib.request.urlopen

        def boom(req, timeout=None):
            raise self.mod.urllib.error.HTTPError(req.full_url, 401, "SECRET-SENTINEL-123", {}, None)

        self.mod.urllib.request.urlopen = boom
        try:
            with self.assertRaises(self.mod.SendError) as e:
                self.mod.todoist_http("GET", "/projects")
            self.assertNotIn("SECRET", str(e.exception))
            self.assertIn("401", str(e.exception))
        finally:
            self.mod.urllib.request.urlopen = real
            os.environ.pop("TODOIST_API_KEY", None)

    def test_missing_token_message(self):
        saved = {k: os.environ.pop(k, None) for k in ("TODOIST_API_KEY", "TODOIST_API_TOKEN", "HERMES_HOME", "LOCALAPPDATA")}
        try:
            with self.assertRaises(self.mod.SendError) as e:
                self.mod.todoist_http("GET", "/projects")
            self.assertEqual(str(e.exception), "Todoist isn't set up (no TODOIST_API_KEY for this Hermes profile)")
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v


class TodoistTokenScopeTest(unittest.TestCase):
    """The Todoist token comes only from the active profile; bound profiles never read the launch env.

    Synthetic only: temporary homes and sentinel tokens. Environment values,
    hermes_constants and agent.secret_scope are replaced for each test (the host's
    resolver by a synthetic stand-in), and urlopen fails the test, so nothing
    touches a real profile, credential or the network."""

    KEYS = ("TODOIST_API_KEY", "TODOIST_API_TOKEN", "HERMES_HOME", "HERMES_DATA_DIR_SUFFIX", "LOCALAPPDATA")
    HOST_MODULES = ("hermes_constants", "agent", "agent.secret_scope")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = str(Path(self.tmp.name) / "notes")
        self.saved_env = {k: os.environ.pop(k, None) for k in self.KEYS}
        self.saved_modules = {m: sys.modules.get(m, ImportError) for m in self.HOST_MODULES}
        self.saved_path = list(sys.path)
        self.override = None
        self.constants = SimpleNamespace(get_hermes_home_override=lambda: self.override)
        sys.modules["hermes_constants"] = self.constants
        sys.modules["agent.secret_scope"] = None  # no host resolver unless a test installs one
        _, self.mod = load()
        self.home = Path(self.tmp.name) / "home"
        # Hermes keeps its home in %LOCALAPPDATA%\hermes on Windows and ~/.hermes elsewhere.
        self.default = self.home / "AppData" / "Local" / "hermes" if os.name == "nt" else self.home / ".hermes"
        self.real_urlopen = self.mod.urllib.request.urlopen

        def no_network(req, timeout=None):
            raise AssertionError("network attempted in a token-scope test")

        self.mod.urllib.request.urlopen = no_network
        self.write_env(self.default, "TODOIST_API_KEY=DEFAULT-PROFILE-SENTINEL")

    def tearDown(self):
        self.mod.urllib.request.urlopen = self.real_urlopen
        sys.path[:] = self.saved_path
        for m, saved in self.saved_modules.items():
            if saved is ImportError:
                sys.modules.pop(m, None)
            else:
                sys.modules[m] = saved
        for k in self.KEYS:
            os.environ.pop(k, None)
            if self.saved_env[k] is not None:
                os.environ[k] = self.saved_env[k]
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def write_env(self, home, *lines):
        home.mkdir(parents=True, exist_ok=True)
        (home / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def profile(self, name):
        return self.default / "profiles" / name

    def host_scope(self, *, multiplex=False, mapping=None, override_secret=None, get_secret=None):
        """A synthetic agent.secret_scope following the host's documented get_secret rules."""
        def host_get_secret(name, default=None):
            if mapping is not None:
                if name in mapping:
                    return mapping[name]
                return default if multiplex else os.environ.get(name, default)
            if multiplex:
                raise RuntimeError("synthetic UnscopedSecretError TODOIST-ERROR-SENTINEL")
            return os.environ.get(name, default)  # the host's single-profile fallthrough
        scope = SimpleNamespace(is_multiplex_active=lambda: multiplex,
                                current_secret_scope=lambda: mapping,
                                get_secret=get_secret or host_get_secret)
        if override_secret is not None:
            scope.override_home_secret = override_secret
        sys.modules["agent.secret_scope"] = scope
        return scope

    def test_token_lookup_never_opens_default_explicit_or_bound_env_files(self):
        explicit = self.profile("explicit")
        bound = self.profile("bound")
        self.write_env(explicit, "TODOIST_API_KEY=EXPLICIT-FILE-SENTINEL")
        self.write_env(bound, "TODOIST_API_KEY=BOUND-FILE-SENTINEL")
        os.environ.pop("HERMES_HOME", None)
        self.host_scope(
            override_secret=lambda name: None,
            get_secret=lambda name, default=None: default,
        )

        real_read_text, real_open = Path.read_text, Path.open

        def no_env_read(path, *args, **kwargs):
            if path.name == ".env":
                raise AssertionError("Todoist lookup opened a .env file")
            return real_read_text(path, *args, **kwargs)

        def no_env_open(path, *args, **kwargs):
            if path.name == ".env":
                raise AssertionError("Todoist lookup opened a .env file")
            return real_open(path, *args, **kwargs)

        with patch.object(Path, "read_text", no_env_read), patch.object(Path, "open", no_env_open):
            self.assertIsNone(self.mod._todoist_token())  # default Hermes home
            os.environ["HERMES_HOME"] = str(explicit)
            self.assertIsNone(self.mod._todoist_token())  # explicit HERMES_HOME
            self.override = str(bound)
            self.assertIsNone(self.mod._todoist_token())  # host-bound profile

    def test_bound_profile_without_host_resolver_fails_closed_with_launch_token(self):
        bound = self.profile("bound")
        self.write_env(bound, "TODOIST_API_KEY=BOUND-FILE-SENTINEL")
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"
        self.override = str(bound)
        self.assert_fails_closed()

    def test_bound_profile_without_override_home_secret_fails_closed_with_launch_token(self):
        bound = self.profile("bound")
        self.write_env(bound, "TODOIST_API_KEY=BOUND-FILE-SENTINEL")
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"
        self.override = str(bound)
        self.host_scope(mapping={})  # resolver exists, but has no override_home_secret
        self.assert_fails_closed()

    def assert_fails_closed(self):
        with self.assertRaises(self.mod.SendError) as e:
            self.mod._todoist_token()
        self.assertEqual(str(e.exception), self.mod._SCOPE_FAILED)
        with self.assertRaises(self.mod.SendError) as e:
            self.mod.todoist_http("GET", "/projects")  # urlopen would fail the test
        for leaked in ("SENTINEL", self.tmp.name, ".hermes", ".env"):
            self.assertNotIn(leaked, str(e.exception))

    def test_single_profile_environment_wins(self):
        work = self.profile("work")
        self.write_env(work, "TODOIST_API_KEY=WORK-PROFILE-SENTINEL")
        os.environ["HERMES_HOME"] = str(work)
        os.environ["TODOIST_API_TOKEN"] = "ENV-TOKEN-SENTINEL"
        self.assertEqual(self.mod._todoist_token(), "ENV-TOKEN-SENTINEL")
        os.environ["TODOIST_API_KEY"] = "ENV-KEY-SENTINEL"
        self.assertEqual(self.mod._todoist_token(), "ENV-KEY-SENTINEL")

    def test_default_when_host_constants_unavailable(self):
        sys.modules["hermes_constants"] = None  # import raises ImportError
        os.environ["TODOIST_API_KEY"] = "STANDALONE-ENV-SENTINEL"
        self.assertEqual(self.mod._todoist_token(), "STANDALONE-ENV-SENTINEL")
        os.environ.pop("TODOIST_API_KEY")
        self.assertIsNone(self.mod._todoist_token())  # default .env is deliberately ignored

    def test_bound_profile_uses_host_scoped_secret(self):
        self.override = str(self.profile("bound"))
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"
        asked = []
        scope = self.host_scope(mapping={}, override_secret=lambda name: asked.append(name) or (
            "HOST-SCOPED-SENTINEL" if name == "TODOIST_API_TOKEN" else None))
        self.assertEqual(scope.get_secret("TODOIST_API_KEY"), "LAUNCH-PROFILE-SENTINEL")
        self.assertEqual(self.mod._todoist_token(), "HOST-SCOPED-SENTINEL")
        self.assertEqual(asked, ["TODOIST_API_KEY", "TODOIST_API_TOKEN"])

    def test_bound_profile_host_error_fails_closed(self):
        self.override = str(self.profile("bound"))
        self.write_env(self.profile("bound"), "TODOIST_API_KEY=BOUND-PROFILE-SENTINEL")
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"

        def broken(name):
            raise OSError("synthetic secret source failure " + self.tmp.name)
        self.host_scope(override_secret=broken)
        self.assert_fails_closed()

    def test_override_getter_error_fails_closed(self):
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"

        def broken():
            raise RuntimeError("synthetic scope failure")
        self.constants.get_hermes_home_override = broken
        self.assert_fails_closed()

    # --- R1: multiplexing and secret scopes go through the host's resolver ----------------

    def test_unscoped_multiplex_fails_closed(self):
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"  # default .env also has one
        self.host_scope(multiplex=True)
        self.assert_fails_closed()

    def test_scoped_multiplex_uses_scope_only(self):
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"
        self.host_scope(multiplex=True, mapping={"TODOIST_API_TOKEN": "SCOPED-PROFILE-SENTINEL"})
        self.assertEqual(self.mod._todoist_token(), "SCOPED-PROFILE-SENTINEL")
        self.host_scope(multiplex=True, mapping={})  # miss: no env, no default-profile .env
        self.assertIsNone(self.mod._todoist_token())

    def test_host_secret_miss_returns_none_without_file_fallback(self):
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"
        self.host_scope(mapping={}, get_secret=lambda name, default=None: default)  # routed scope
        self.assertIsNone(self.mod._todoist_token())  # resolver miss is final despite env and .env

    def test_host_resolver_is_authoritative_on_miss(self):
        os.environ["TODOIST_API_KEY"] = "LAUNCH-PROFILE-SENTINEL"
        self.host_scope(get_secret=lambda name, default=None: default)
        self.assertIsNone(self.mod._todoist_token())  # no direct env or .env fallback

    def test_broken_host_resolver_import_fails_closed(self):
        src = Path(self.tmp.name) / "hostsrc" / "agent"
        src.mkdir(parents=True)
        (src / "__init__.py").write_text("", encoding="utf-8")
        sys.path.insert(0, str(src.parent))
        for body in ("import synthetic_missing_host_dependency\n", "raise RuntimeError('synthetic')\n"):
            (src / "secret_scope.py").write_text(body, encoding="utf-8")
            for m in ("agent", "agent.secret_scope"):
                sys.modules.pop(m, None)
            self.assert_fails_closed()

if __name__ == "__main__":
    unittest.main()
