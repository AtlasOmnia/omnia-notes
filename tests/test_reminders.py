"""Tests for reminders.py (hermes_notes_send_checklist). Fakes only: no real Todoist
task or Apple Reminder is ever created."""
import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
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
        self.core, self.mod = load()
        FakeService.calls = []
        FakeService.fail_on = set()
        FakeService.mod = self.mod
        self.note = self.core.create_note(None, NOTE)

    def tearDown(self):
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
        saved = {k: os.environ.pop(k, None) for k in ("TODOIST_API_KEY", "TODOIST_API_TOKEN", "HERMES_HOME")}
        real_home = self.mod.Path.home
        self.mod.Path.home = staticmethod(lambda: Path(self.tmp.name))
        try:
            with self.assertRaises(self.mod.SendError) as e:
                self.mod.todoist_http("GET", "/projects")
            self.assertIn("isn't set up", str(e.exception))
        finally:
            self.mod.Path.home = real_home
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v


class TodoistTokenScopeTest(unittest.TestCase):
    """The Todoist token comes from the environment, else only the active profile's .env.

    Synthetic only: a temporary HOME with made-up profiles and sentinel tokens. Path.home,
    the HERMES_HOME/TODOIST_* variables and hermes_constants are replaced for each test,
    and urlopen is replaced with a function that fails the test, so nothing touches a real
    profile, a real credential or the network."""

    KEYS = ("TODOIST_API_KEY", "TODOIST_API_TOKEN", "HERMES_HOME")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = str(Path(self.tmp.name) / "notes")
        self.saved_env = {k: os.environ.pop(k, None) for k in self.KEYS}
        self.saved_constants = sys.modules.get("hermes_constants", ImportError)
        self.override = None
        sys.modules["hermes_constants"] = SimpleNamespace(get_hermes_home_override=lambda: self.override)
        _, self.mod = load()
        self.home = Path(self.tmp.name) / "home"
        self.default = self.home / ".hermes"
        self.real_home, self.real_urlopen = self.mod.Path.home, self.mod.urllib.request.urlopen
        self.mod.Path.home = staticmethod(lambda: self.home)

        def no_network(req, timeout=None):
            raise AssertionError("network attempted in a token-scope test")

        self.mod.urllib.request.urlopen = no_network
        self.write_env(self.default, "TODOIST_API_KEY=DEFAULT-PROFILE-SENTINEL")

    def tearDown(self):
        self.mod.Path.home, self.mod.urllib.request.urlopen = self.real_home, self.real_urlopen
        if self.saved_constants is ImportError:
            sys.modules.pop("hermes_constants", None)
        else:
            sys.modules["hermes_constants"] = self.saved_constants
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

    def test_environment_variable_still_wins(self):
        work = self.profile("work")
        self.write_env(work, "TODOIST_API_KEY=WORK-PROFILE-SENTINEL")
        os.environ["HERMES_HOME"] = str(work)
        os.environ["TODOIST_API_TOKEN"] = "ENV-TOKEN-SENTINEL"
        self.assertEqual(self.mod._todoist_token(), "ENV-TOKEN-SENTINEL")
        os.environ["TODOIST_API_KEY"] = "ENV-KEY-SENTINEL"
        self.assertEqual(self.mod._todoist_token(), "ENV-KEY-SENTINEL")

    def test_explicit_hermes_home_never_reads_default_profile_env(self):
        empty = self.profile("empty")
        self.write_env(empty, "OTHER_SETTING=1")
        os.environ["HERMES_HOME"] = str(empty)
        self.assertEqual(self.mod._env_files(), [empty / ".env"])
        self.assertIsNone(self.mod._todoist_token())
        with self.assertRaises(self.mod.SendError) as e:
            self.mod.todoist_http("GET", "/projects")
        self.assertIn("isn't set up", str(e.exception))
        self.assertNotIn("SENTINEL", str(e.exception))
        self.assertNotIn("~/.hermes", str(e.exception))

    def test_explicit_hermes_home_without_env_file_fails_closed(self):
        os.environ["HERMES_HOME"] = str(self.profile("missing"))
        self.assertIsNone(self.mod._todoist_token())

    def test_explicit_hermes_home_uses_its_own_env(self):
        work = self.profile("work")
        self.write_env(work, "export TODOIST_API_TOKEN='WORK-PROFILE-SENTINEL'")
        os.environ["HERMES_HOME"] = str(work)
        self.assertEqual(self.mod._todoist_token(), "WORK-PROFILE-SENTINEL")

    def test_hermes_home_expands_user_like_the_host(self):
        work = self.profile("work")
        self.write_env(work, "TODOIST_API_KEY=WORK-PROFILE-SENTINEL")
        real_expand = self.mod.os.path.expanduser
        self.mod.os.path.expanduser = lambda p: str(self.home) + p[1:] if p.startswith("~/") else real_expand(p)
        try:
            os.environ["HERMES_HOME"] = "~/.hermes/profiles/work"
            self.assertEqual(self.mod._env_files(), [work / ".env"])
            self.assertEqual(self.mod._todoist_token(), "WORK-PROFILE-SENTINEL")
        finally:
            self.mod.os.path.expanduser = real_expand

    def test_default_profile_env_when_hermes_home_unset_or_blank(self):
        self.assertEqual(self.mod._env_files(), [self.default / ".env"])
        self.assertEqual(self.mod._todoist_token(), "DEFAULT-PROFILE-SENTINEL")
        os.environ["HERMES_HOME"] = "   "
        self.assertEqual(self.mod._todoist_token(), "DEFAULT-PROFILE-SENTINEL")

    def test_default_when_host_constants_unavailable(self):
        sys.modules["hermes_constants"] = None  # import raises ImportError
        self.assertEqual(self.mod._todoist_token(), "DEFAULT-PROFILE-SENTINEL")
        sys.modules["hermes_constants"] = SimpleNamespace()  # older host without the override getter
        self.assertEqual(self.mod._todoist_token(), "DEFAULT-PROFILE-SENTINEL")

    def test_bound_profile_override_wins_over_process_hermes_home(self):
        bound, process = self.profile("bound"), self.profile("process")
        self.write_env(process, "TODOIST_API_KEY=PROCESS-PROFILE-SENTINEL")
        os.environ["HERMES_HOME"] = str(process)
        self.override = str(bound)
        self.write_env(bound, "OTHER_SETTING=1")
        self.assertEqual(self.mod._env_files(), [bound / ".env"])
        self.assertIsNone(self.mod._todoist_token())
        self.write_env(bound, "TODOIST_API_KEY=BOUND-PROFILE-SENTINEL")
        self.assertEqual(self.mod._todoist_token(), "BOUND-PROFILE-SENTINEL")


if __name__ == "__main__":
    unittest.main()
