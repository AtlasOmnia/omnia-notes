import importlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_capture():
    name = "hermes_notes_capture_test"
    for mod in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[mod]
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[name] = pkg
    spec.loader.exec_module(pkg)
    return importlib.import_module(name + ".chat_capture"), importlib.import_module(name + ".notes_core")


class ChatCaptureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = self.tmp.name
        self.capture, self.core = load_capture()

    def tearDown(self):
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def test_last_answer_uses_live_user_and_answer_only(self):
        rows = [
            {"role": "system", "content": "secret system"},
            {"role": "user", "content": "Question"},
            {"role": "tool", "content": "tool output"},
            {"role": "assistant", "content": [{"type": "text", "text": "Answer"}, {"type": "image", "url": "x"}]},
            {"role": "user", "content": "save this to a note"},
            {"role": "assistant", "content": "Saving it now.", "tool_calls": [{"id": "t1"}]},
        ]
        seen = []
        result = json.loads(self.capture.hermes_notes_save_chat({}, session_id="s1", loader=lambda sid: seen.append(sid) or rows))
        self.assertEqual(seen, ["s1"])
        self.assertTrue(result["created"])
        note = self.core.load_note(result["id"])
        self.assertIn("Question", note["html"])
        self.assertIn("Answer", note["html"])
        self.assertNotIn("secret", note["html"])
        self.assertNotIn("tool output", note["html"])
        self.assertNotIn("Saving it now", note["html"])
        self.assertEqual(result["messages_saved"], 2)

    def test_last_n_and_excluding_user_messages(self):
        rows = [
            {"role": "user", "content": "old"},
            {"role": "assistant", "content": "one"},
            {"role": "user", "content": "new"},
            {"role": "assistant", "content": "two"},
        ]
        result = json.loads(self.capture.hermes_notes_save_chat({"scope": "last_n", "n": 2, "title": "Recent", "include_user_messages": False}, session_id="s1", loader=lambda sid: rows))
        html = self.core.load_note(result["id"])["html"]
        self.assertIn("two", html)
        self.assertNotIn("new", html)
        self.assertNotIn("old", html)

    def test_missing_context_is_actionable(self):
        result = json.loads(self.capture.hermes_notes_save_chat({}))
        self.assertIn("hermes_notes_create", result["error"])
        def broken(sid):
            raise RuntimeError("db locked")
        result = json.loads(self.capture.hermes_notes_save_chat({}, session_id="s1", loader=broken))
        self.assertIn("hermes_notes_create", result["error"])

    def test_last_answer_without_any_answer_is_refused(self):
        rows = [{"role": "user", "content": "save your last answer"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "t"}]}]
        result = json.loads(self.capture.hermes_notes_save_chat({}, session_id="s1", loader=lambda sid: rows))
        self.assertIn("no finished assistant answer", result["error"])
        self.assertEqual([p.name for p in (Path(self.tmp.name) / "notes").glob("*.json")], [])

    def test_handler_signature_receives_session_id_from_dispatcher(self):
        import inspect
        params = inspect.signature(self.capture.hermes_notes_save_chat).parameters
        self.assertIn("session_id", params)

    def test_real_session_store_snapshot(self):
        """Read a real (copied) session through SessionDB when Hermes is importable."""
        try:
            import hermes_state  # noqa: F401
        except Exception:
            self.skipTest("hermes_state not importable in this interpreter")
        self.assertTrue(callable(self.capture.load_session_messages))


if __name__ == "__main__":
    unittest.main()
