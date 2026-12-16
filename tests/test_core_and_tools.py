"""Tests for notes_core (nested folders, cross-process lock, orphan sweep),
notes_markdown, and the agent tools. Run from the plugin root:

    python -m pytest -q -p no:cacheprovider tests/
"""
import importlib
import importlib.util
import json
import multiprocessing
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_package():
    """Import the plugin dir as a package (its name has a hyphen)."""
    name = "hermes_notes_pkg"
    for mod in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
        del sys.modules[mod]
    spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[name] = pkg
    spec.loader.exec_module(pkg)
    core = importlib.import_module(name + ".notes_core")
    md = importlib.import_module(name + ".notes_markdown")
    tools = importlib.import_module(name + ".tools")
    return pkg, core, md, tools


def _hold_lock(store, ready, release):
    os.environ["HERMES_NOTES_DIR"] = store
    sys.path.insert(0, str(ROOT))
    import notes_core  # noqa: E402

    with notes_core.locked():
        ready.set()
        release.wait(10)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = self.tmp.name
        self.pkg, self.core, self.md, self.tools = _load_package()

    def tearDown(self):
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def call(self, tool, **args):
        return json.loads(self.tools.HANDLERS[tool](args))


class FolderTreeTest(Base):
    def test_nested_create_paths_and_depth_limit(self):
        c = self.core
        school = c.create_folder("School")
        math = c.create_folder("Math", school["id"])
        alg = c.create_folder("Algebra", math["id"])
        self.assertEqual(c.folder_paths()[alg["id"]], "School / Math / Algebra")
        listed = {f["id"]: f["parent_id"] for f in c.folder_list()}
        self.assertEqual(listed[math["id"]], school["id"])
        self.assertIsNone(listed["notes"])
        parent = alg["id"]
        for i in range(2):
            parent = c.create_folder(f"L{4 + i}", parent)["id"]
        with self.assertRaises(c.NotesError) as e:
            c.create_folder("too deep", parent)
        self.assertEqual(e.exception.status, 400)
        with self.assertRaises(c.NotesError):
            c.create_folder("x", "notes")
        with self.assertRaises(c.NotesError):
            c.create_folder("x", "nonexistent")

    def test_move_rejects_cycles_and_depth(self):
        c = self.core
        a = c.create_folder("A")
        b = c.create_folder("B", a["id"])
        d = c.create_folder("D", b["id"])
        for bad in (a["id"], b["id"], d["id"]):
            with self.assertRaises(c.NotesError):
                c.update_folder(a["id"], parent_id=bad)
        with self.assertRaises(c.NotesError):
            c.update_folder("notes", name="Renamed")
        x = c.create_folder("X")
        y = c.create_folder("Y", x["id"])
        z = c.create_folder("Z", y["id"])
        # A(3 levels) under Z (depth 3) would reach 6 levels.
        with self.assertRaises(c.NotesError):
            c.update_folder(a["id"], parent_id=z["id"])
        c.update_folder(a["id"], parent_id=y["id"])  # 2 + 3 = 5 is fine
        self.assertEqual(c.folder_paths()[d["id"]], "X / Y / A / B / D")
        c.update_folder(b["id"], parent_id=None)
        self.assertEqual(c.folder_paths()[d["id"]], "B / D")

    def test_delete_removes_subtree_and_trashes_notes(self):
        c = self.core
        a = c.create_folder("A")
        b = c.create_folder("B", a["id"])
        keep = c.create_folder("Keep")
        n1 = c.create_note(a["id"], "<div>one</div>")
        n2 = c.create_note(b["id"], "<div>two</div>")
        n3 = c.create_note(keep["id"], "<div>three</div>")
        res = c.delete_folder(a["id"])
        self.assertEqual((res["folders_removed"], res["notes_trashed"]), (2, 2))
        self.assertEqual({f["id"] for f in c.load_folders()}, {keep["id"]})
        for n in (n1, n2):
            note = c.load_note(n["id"])
            self.assertTrue(note["deleted_at"])
            self.assertEqual(note["folder_id"], "notes")
        self.assertFalse(c.load_note(n3["id"])["deleted_at"])

    def test_malformed_parents_are_top_level(self):
        c = self.core
        c.save_folders([
            {"id": "a", "name": "A", "parent_id": "b"},
            {"id": "b", "name": "B", "parent_id": "a"},
            {"id": "c", "name": "C", "parent_id": "ghost"},
            {"id": "d", "name": "D", "parent_id": "d"},
            {"id": "e", "name": "E"},
        ])
        parents = {f["id"]: f["parent_id"] for f in c.folder_list() if not f["builtin"]}
        self.assertEqual(parents, {"a": None, "b": None, "c": None, "d": None, "e": None})
        self.assertEqual(c.folder_paths()["c"], "C")


class LockTest(Base):
    def test_lock_is_reentrant_and_cross_process(self):
        c = self.core
        with c.locked():
            with c.locked():
                pass
        ctx = multiprocessing.get_context("spawn")
        ready, release = ctx.Event(), ctx.Event()
        proc = ctx.Process(target=_hold_lock, args=(self.tmp.name, ready, release))
        proc.start()
        try:
            self.assertTrue(ready.wait(20))
            old = c.LOCK_TIMEOUT_S
            c.LOCK_TIMEOUT_S = 0.3
            try:
                started = time.monotonic()
                with self.assertRaises(c.NotesError) as e:
                    with c.locked():
                        pass
                self.assertEqual(e.exception.status, 503)
                self.assertGreaterEqual(time.monotonic() - started, 0.25)
            finally:
                c.LOCK_TIMEOUT_S = old
        finally:
            release.set()
            proc.join(20)
        with c.locked():
            pass


class OrphanSweepTest(Base):
    def _att(self, att_id, note_id, created):
        d = self.core.att_dir()
        (d / f"{att_id}.bin").write_bytes(b"x")
        self.core.atomic_write(d / f"{att_id}.json", {"id": att_id, "note_id": note_id, "created_at": created})

    def test_unreferenced_attachments_removed_after_grace(self):
        c = self.core
        note = c.create_note(None, '<div><img data-hn-att="keep1"></div>')
        old = c.now() - 10 * 86400
        self._att("keep1", note["id"], old)
        self._att("drop1", note["id"], old)
        self._att("ghost1", "nonexistentnote", old)
        self.assertEqual(c.sweep_orphan_attachments(force=True), 0)  # first sighting only marks
        self.assertTrue(c.load_att("drop1")["orphaned_at"])
        self.assertNotIn("orphaned_at", c.load_att("keep1"))
        # Re-referenced within the grace period: the mark is cleared.
        c.update_note(note["id"], {"html": note["html"] + '<div><img data-hn-att="drop1"></div>'})
        c.sweep_orphan_attachments(force=True)
        self.assertNotIn("orphaned_at", c.load_att("drop1"))
        c.update_note(note["id"], {"html": '<div><img data-hn-att="keep1"></div>'})
        c.sweep_orphan_attachments(force=True)
        real_now = c.now
        c.now = lambda: real_now() + c.ORPHAN_GRACE_S + 5
        try:
            self.assertEqual(c.sweep_orphan_attachments(force=True), 2)
        finally:
            c.now = real_now
        self.assertIsNotNone(c.load_att("keep1"))
        self.assertIsNone(c.load_att("drop1"))
        self.assertIsNone(c.load_att("ghost1"))
        self.assertFalse((c.att_dir() / "drop1.bin").exists())

    def test_locked_notes_are_skipped_and_sweep_is_throttled(self):
        c = self.core
        note = c.create_note(None, "")
        n = c.load_note(note["id"])
        n.update(locked=True, enc={"iv": "a", "ct": "b"})
        c.save_note(n)
        self._att("lockedatt", note["id"], c.now() - 99 * 86400)
        c.sweep_orphan_attachments(force=True)
        self.assertNotIn("orphaned_at", c.load_att("lockedatt"))
        c.sweep_orphan_attachments()  # throttled: no work, no error
        self.assertEqual(c.sweep_orphan_attachments(), 0)


class MarkdownTest(Base):
    def test_markdown_to_html_blocks_and_escaping(self):
        h = self.md.markdown_to_html(
            "# Trip <plan>\nPack **bags** & *maps* ~~old~~\n- [ ] passport\n- [x] tickets\n"
            "- a\n  - b\n1. one\n2. two\n> quoted\n\n```\n<raw> & code\n```\nsee [docs](https://ex.com/a?b=1&c=2) "
            "and https://ex.org. #travel [bad](javascript:alert(1))"
        )
        self.assertIn("<h1>Trip &lt;plan&gt;</h1>", h)
        self.assertIn("<div>Pack <b>bags</b> &amp; <i>maps</i> <s>old</s></div>", h)
        self.assertIn('<ul class="hn-checklist"><li data-checked="false">passport</li><li data-checked="true">tickets</li></ul>', h)
        self.assertIn("<ul><li>a<ul><li>b</li></ul></li></ul>", h)
        self.assertIn("<ol><li>one</li><li>two</li></ol>", h)
        self.assertIn("<blockquote><div>quoted</div></blockquote>", h)
        self.assertIn("<pre>&lt;raw&gt; &amp; code</pre>", h)
        self.assertIn('<a href="https://ex.com/a?b=1&amp;c=2">docs</a>', h)
        self.assertIn('<a href="https://ex.org">https://ex.org</a>.', h)
        self.assertNotIn('href="javascript', h)
        self.assertNotIn("<script", self.md.markdown_to_html("<script>alert(1)</script>"))

    def test_roundtrip_through_markdown(self):
        src = "# Groceries\n- [ ] milk\n- [x] eggs\n- fruit\n  - apples\n1. first\n> note\n**bold** and *it*"
        back = self.md.html_to_markdown(self.md.markdown_to_html(src))
        self.assertEqual(back, src)

    def test_html_to_markdown_editor_markup(self):
        html = ('<div>Title</div><div>Line with <a href="https://x.org">link</a></div>'
                '<div><img data-hn-att="abc" alt="photo.png"></div>'
                '<div><span class="hn-file" data-hn-att="f1" data-name="a.pdf">a.pdf</span></div>'
                '<table class="hn-table"><tr><td>a</td><td>b|c</td></tr><tr><td>1</td><td>2</td></tr></table>'
                '<script>bad()</script>')
        md = self.md.html_to_markdown(html)
        self.assertEqual(md.splitlines()[:4], ["Title", "Line with [link](https://x.org)", "[Image: photo.png]", "[Attachment: a.pdf]"])
        self.assertIn("| a | b\\|c |", md)
        self.assertIn("| --- | --- |", md)
        self.assertNotIn("bad()", md)


class ToolsTest(Base):
    def test_register_exposes_all_tools_and_the_consent_hook(self):
        seen, hooks = [], []
        ctx = types.SimpleNamespace(register_tool=lambda **kw: seen.append(kw), register_hook=lambda n, cb: hooks.append(n))
        self.pkg.register(ctx)
        self.assertEqual(len(seen), 11)  # 5 core + add_to_list, digest, save_chat, send_checklist, delete preview/confirm
        self.assertEqual(len({k["name"] for k in seen}), 11)
        self.assertEqual(hooks, ["pre_llm_call"])
        for kw in seen:
            self.assertEqual(kw["toolset"], "hermes-notes")
            self.assertEqual(kw["schema"]["name"], kw["name"])
            self.assertFalse(kw["schema"]["parameters"]["additionalProperties"])

    def test_create_search_read_folders(self):
        r = self.call("hermes_notes_folders", action="create", name="School")
        self.assertTrue(r["created"])
        r = self.call("hermes_notes_folders", action="create", name="Math", parent="School")
        self.assertEqual(r["path"], "School / Math")
        self.assertIn("already exists", self.call("hermes_notes_folders", action="create", name="math", parent="school")["error"])
        n = self.call("hermes_notes_create", text="# Homework\n- [ ] page 12 #school", folder="School / Math")
        self.assertEqual((n["title"], n["folder"]), ("Homework", "School / Math"))
        self.call("hermes_notes_create", text="Groceries\nmilk")
        self.assertEqual(self.call("hermes_notes_search", folder="School")["total"], 1)
        self.assertEqual(self.call("hermes_notes_search", folder="School", include_subfolders=False)["total"], 0)
        self.assertEqual(self.call("hermes_notes_search", query="PAGE 12")["notes"][0]["id"], n["id"])
        self.assertEqual(self.call("hermes_notes_search", tag="#school")["total"], 1)
        self.assertEqual(self.call("hermes_notes_search")["total"], 2)
        read = self.call("hermes_notes_read", id=n["id"])
        self.assertEqual(read["text"], "# Homework\n- [ ] page 12 #school")
        self.assertEqual(read["rev"], 1)
        folders = self.call("hermes_notes_folders")["folders"]
        self.assertEqual([f["path"] for f in folders], ["Notes", "School", "School / Math"])
        self.assertEqual(folders[2]["depth"], 2)
        self.assertIn("no folder", self.call("hermes_notes_create", text="x", folder="Nope")["error"])

    def test_ambiguous_folder_names(self):
        self.call("hermes_notes_folders", action="create", name="A")
        self.call("hermes_notes_folders", action="create", name="B")
        self.call("hermes_notes_folders", action="create", name="Ideas", parent="A")
        self.call("hermes_notes_folders", action="create", name="Ideas", parent="B")
        err = self.call("hermes_notes_create", text="x", folder="Ideas")["error"]
        self.assertIn("ambiguous", err)
        self.assertIn("A / Ideas", err)
        self.assertEqual(self.call("hermes_notes_create", text="x", folder="b/ideas")["folder"], "B / Ideas")

    def test_update_modes_conflicts_history_and_restore(self):
        n = self.call("hermes_notes_create", text="# List\n- one")
        r = self.call("hermes_notes_update", id=n["id"], text="- two")
        self.assertEqual((r["updated"], r["rev"], r["previous_rev_saved"]), (True, 2, 1))
        self.assertEqual(self.call("hermes_notes_read", id=n["id"])["text"], "# List\n- one\n- two")
        self.assertIn("needs base_rev", self.call("hermes_notes_update", id=n["id"], mode="replace", text="x")["error"])
        stale = self.call("hermes_notes_update", id=n["id"], mode="replace", text="x", base_rev=1)
        self.assertEqual(stale["current_rev"], 2)
        r = self.call("hermes_notes_update", id=n["id"], mode="replace", text="# New", base_rev=2)
        self.assertEqual(r["title"], "New")
        read = self.call("hermes_notes_read", id=n["id"])
        self.assertEqual([h["rev"] for h in read["history"]], [2, 1])
        r = self.call("hermes_notes_update", id=n["id"], mode="restore", restore_rev=1, base_rev=read["rev"])
        self.assertEqual(self.call("hermes_notes_read", id=n["id"])["text"], "# List\n- one")
        self.assertIn("available", self.call("hermes_notes_update", id=n["id"], mode="restore", restore_rev=99, base_rev=r["rev"]))
        # move + pin without text changes takes no snapshot
        self.call("hermes_notes_folders", action="create", name="Lists")
        r = self.call("hermes_notes_update", id=n["id"], mode="none", folder="Lists", pinned=True)
        self.assertEqual((r["folder"], r["pinned"]), ("Lists", True))
        self.assertNotIn("previous_rev_saved", r)
        self.assertEqual(len(self.call("hermes_notes_read", id=n["id"])["history"]), 3)
        self.assertIn("nothing to change", self.call("hermes_notes_update", id=n["id"], mode="none")["error"])

    def test_guards_locked_trashed_attachments(self):
        c = self.core
        locked = c.create_note(None, "")
        ln = c.load_note(locked["id"])
        ln.update(locked=True, locked_title="Secret plan", enc={"iv": "a", "ct": "b"})
        c.save_note(ln)
        read = self.call("hermes_notes_read", id=locked["id"])
        self.assertIsNone(read["text"])
        self.assertEqual(read["title"], "Secret plan")
        self.assertIn("locked", self.call("hermes_notes_update", id=locked["id"], text="x")["error"])
        self.assertEqual(self.call("hermes_notes_search", query="secret")["total"], 1)
        trashed = c.create_note(None, "<div>gone</div>")
        tn = c.load_note(trashed["id"])
        tn["deleted_at"] = c.now()
        c.save_note(tn)
        self.assertIn("Recently Deleted", self.call("hermes_notes_update", id=trashed["id"], text="x")["error"])
        self.assertEqual(self.call("hermes_notes_search", query="gone")["total"], 0)
        att = c.create_note(None, '<div>pic</div><div><img data-hn-att="img1" alt="a.png"></div>')
        self.assertIn("attachments", self.call("hermes_notes_update", id=att["id"], mode="replace", text="x", base_rev=1)["error"])
        r = self.call("hermes_notes_update", id=att["id"], text="caption")
        self.assertIn('data-hn-att="img1"', c.load_note(att["id"])["html"])
        self.assertEqual(r["rev"], 2)

    def test_bad_arguments(self):
        for tool, args in (
            ("hermes_notes_read", {"id": "../etc"}),
            ("hermes_notes_read", {"id": "a", "max_chars": "lots"}),
            ("hermes_notes_create", {"text": "   "}),
            ("hermes_notes_create", {"text": "x" * (self.tools.MAX_TEXT_CHARS + 1)}),
            ("hermes_notes_update", {"id": "abc", "mode": "delete"}),
            ("hermes_notes_folders", {"action": "remove"}),
            ("hermes_notes_folders", {"action": "create"}),
        ):
            self.assertIn("error", self.call(tool, **args), (tool, args))
        self.assertEqual(self.call("hermes_notes_read", id="missingnote")["error"], "note not found")


if __name__ == "__main__":
    unittest.main()
