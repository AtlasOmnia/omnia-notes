"""Backend tests for hermes-notes. Run: python -m unittest test_plugin_api (from this dir)."""
import importlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))


class NotesApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = self.tmp.name
        import plugin_api
        self.mod = importlib.reload(plugin_api)
        app = FastAPI()
        app.include_router(self.mod.router, prefix="/api/plugins/hermes-notes")
        self.c = TestClient(app)
        self.base = "/api/plugins/hermes-notes"

    def tearDown(self):
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def url(self, p):
        return self.base + p

    def test_create_edit_list_and_summary(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        self.assertEqual(n["folder_id"], "notes")
        r = self.c.put(self.url(f"/notes/{n['id']}"), json={"html": "<h1>Groceries</h1><ul><li>milk &amp; eggs</li></ul>", "base_rev": n["rev"]})
        self.assertEqual(r.status_code, 200)
        state = self.c.get(self.url("/state")).json()
        self.assertEqual(state["folders"][0]["id"], "notes")
        s = state["notes"][0]
        self.assertEqual(s["title"], "Groceries")
        self.assertEqual(s["snippet"], "milk & eggs")
        self.assertNotIn("html", s)

    def test_stale_revision_conflict(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        self.c.put(self.url(f"/notes/{n['id']}"), json={"html": "a", "base_rev": n["rev"]})
        r = self.c.put(self.url(f"/notes/{n['id']}"), json={"html": "b", "base_rev": n["rev"]})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.c.get(self.url(f"/notes/{n['id']}")).json()["html"], "a")

    def test_soft_delete_restore_and_permanent_delete(self):
        n = self.c.post(self.url("/notes"), json={"html": "<div>keep</div>"}).json()
        self.assertFalse(self.c.delete(self.url(f"/notes/{n['id']}")).json()["permanent"])
        self.assertIsNotNone(self.c.get(self.url(f"/notes/{n['id']}")).json()["deleted_at"])
        self.assertIsNone(self.c.post(self.url(f"/notes/{n['id']}/restore")).json()["deleted_at"])
        self.c.delete(self.url(f"/notes/{n['id']}"))
        self.assertTrue(self.c.delete(self.url(f"/notes/{n['id']}")).json()["permanent"])
        self.assertEqual(self.c.get(self.url(f"/notes/{n['id']}")).status_code, 404)

    def test_if_empty_only_discards_blank_notes(self):
        blank = self.c.post(self.url("/notes"), json={"html": "<div><br></div>"}).json()
        full = self.c.post(self.url("/notes"), json={"html": "<div>hi</div>"}).json()
        self.assertTrue(self.c.delete(self.url(f"/notes/{blank['id']}?if_empty=true")).json()["removed"])
        self.assertFalse(self.c.delete(self.url(f"/notes/{full['id']}?if_empty=true")).json()["removed"])
        self.assertEqual(self.c.get(self.url(f"/notes/{full['id']}")).status_code, 200)

    def test_folders_move_and_delete_folder_trashes_notes(self):
        f = self.c.post(self.url("/folders"), json={"name": "Work"}).json()
        n = self.c.post(self.url("/notes"), json={"folder_id": f["id"], "html": "<div>x</div>"}).json()
        self.assertEqual(n["folder_id"], f["id"])
        self.assertEqual(self.c.put(self.url(f"/folders/{f['id']}"), json={"name": "Jobs"}).json()["name"], "Jobs")
        self.assertEqual(self.c.put(self.url(f"/notes/{n['id']}"), json={"folder_id": "nope"}).status_code, 400)
        self.c.delete(self.url(f"/folders/{f['id']}"))
        note = self.c.get(self.url(f"/notes/{n['id']}")).json()
        self.assertEqual(note["folder_id"], "notes")
        self.assertIsNotNone(note["deleted_at"])
        self.assertEqual(self.c.delete(self.url("/folders/notes")).status_code, 400)

    def test_search_ignores_trash_and_markup(self):
        a = self.c.post(self.url("/notes"), json={"html": "<div>Call the <b>plumber</b></div>"}).json()
        b = self.c.post(self.url("/notes"), json={"html": "<div>plumber invoice</div>"}).json()
        self.c.delete(self.url(f"/notes/{b['id']}"))
        self.assertEqual(self.c.get(self.url("/search?q=PLUMBER")).json()["ids"], [a["id"]])
        self.assertEqual(self.c.get(self.url("/search?q=<b>")).json()["ids"], [])

    def test_trash_purged_after_30_days(self):
        n = self.c.post(self.url("/notes"), json={"html": "<div>old</div>"}).json()
        path = Path(self.tmp.name) / "notes" / f"{n['id']}.json"
        data = json.loads(path.read_text())
        data["deleted_at"] = time.time() - 31 * 86400
        path.write_text(json.dumps(data))
        self.assertEqual(self.c.get(self.url("/state")).json()["notes"], [])
        self.assertFalse(path.exists())

    def test_path_traversal_and_bad_ids_rejected(self):
        for bad in ["..%2Fx", "a.b", "x" * 65]:
            self.assertIn(self.c.get(self.url(f"/notes/{bad}")).status_code, (400, 404))
        self.assertFalse(any(p.name.endswith(".json") and p.parent.name != "notes" and p.name != "folders.json"
                             for p in Path(self.tmp.name).rglob("*")))

    def test_atomic_write_leaves_no_temp_files(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        for i in range(5):
            n = self.c.put(self.url(f"/notes/{n['id']}"), json={"html": f"<div>{i}</div>"}).json()
        self.assertEqual([p.name for p in (Path(self.tmp.name) / "notes").iterdir() if p.name.startswith(".tmp-")], [])

    def test_oversize_html_rejected(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        r = self.c.put(self.url(f"/notes/{n['id']}"), json={"html": "x" * (self.mod.MAX_HTML_BYTES + 1)})
        self.assertEqual(r.status_code, 400)

    # ------------------------------------------------------ attachments --

    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

    def upload(self, note_id, name, data, ctype="application/octet-stream"):
        return self.c.post(self.url(f"/notes/{note_id}/attachments"), files={"file": (name, data, ctype)})

    def test_image_and_file_upload_roundtrip(self):
        import base64
        n = self.c.post(self.url("/notes"), json={}).json()
        img = self.upload(n["id"], "photo.png", self.PNG, "application/octet-stream").json()
        self.assertEqual((img["kind"], img["mime"], img["size"]), ("image", "image/png", len(self.PNG)))
        doc = self.upload(n["id"], "../../evil/Report Q3.pdf", b"%PDF-1.7 hello", "application/pdf").json()
        self.assertEqual((doc["kind"], doc["mime"], doc["filename"]), ("file", "application/pdf", "Report Q3.pdf"))
        got = self.c.get(self.url(f"/attachments/{img['id']}")).json()
        self.assertEqual(base64.b64decode(got["data"]), self.PNG)
        # files stay inside the store
        names = sorted(p.name for p in (Path(self.tmp.name) / "attachments").iterdir())
        self.assertEqual(len(names), 4)
        self.assertFalse((Path(self.tmp.name).parent / "evil").exists())

    def test_svg_and_spoofed_types_are_files_not_images(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        svg = self.upload(n["id"], "x.svg", b"<svg onload=alert(1)>", "image/svg+xml").json()
        self.assertEqual((svg["kind"], svg["mime"]), ("file", "application/octet-stream"))
        fake = self.upload(n["id"], "x.png", b"not really a png", "image/png").json()
        self.assertEqual(fake["kind"], "file")

    def test_summary_search_and_browser_follow_references(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        img = self.upload(n["id"], "beach.png", self.PNG).json()
        doc = self.upload(n["id"], "lease.pdf", b"%PDF").json()
        html = f'<div>Trip</div><div><img data-hn-att="{img["id"]}" alt="beach.png"></div><div><span class="hn-file" data-hn-att="{doc["id"]}">lease.pdf</span></div>'
        self.c.put(self.url(f"/notes/{n['id']}"), json={"html": html})
        s = [x for x in self.c.get(self.url("/state")).json()["notes"] if x["id"] == n["id"]][0]
        self.assertEqual((s["attachments"], s["thumb"]), (2, img["id"]))
        self.assertEqual(self.c.get(self.url("/search?q=lease")).json()["ids"], [n["id"]])
        self.assertEqual(len(self.c.get(self.url("/attachments")).json()["attachments"]), 2)
        # removed from the body -> drops out of the browser (but bytes kept for undo)
        self.c.put(self.url(f"/notes/{n['id']}"), json={"html": "<div>Trip</div>"})
        self.assertEqual(self.c.get(self.url("/attachments")).json()["attachments"], [])
        self.assertEqual(self.c.get(self.url(f"/attachments/{img['id']}")).status_code, 200)

    def test_attachment_only_note_is_not_blank_and_dies_with_note(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        img = self.upload(n["id"], "a.png", self.PNG).json()
        self.c.put(self.url(f"/notes/{n['id']}"), json={"html": f'<div><img data-hn-att="{img["id"]}"></div>'})
        self.assertFalse(self.c.delete(self.url(f"/notes/{n['id']}?if_empty=true")).json()["removed"])
        self.c.delete(self.url(f"/notes/{n['id']}"))  # -> Recently Deleted, bytes kept
        self.assertEqual(self.c.get(self.url(f"/attachments/{img['id']}")).status_code, 200)
        self.assertEqual(self.upload(n["id"], "b.png", self.PNG).status_code, 400)
        self.c.post(self.url("/trash/empty"))
        self.assertEqual(self.c.get(self.url(f"/attachments/{img['id']}")).status_code, 404)
        self.assertEqual(list((Path(self.tmp.name) / "attachments").iterdir()), [])

    def test_attachment_limits_and_ids(self):
        n = self.c.post(self.url("/notes"), json={}).json()
        self.assertEqual(self.upload(n["id"], "e.bin", b"").status_code, 400)
        self.mod.MAX_ATTACHMENT_BYTES = 10
        self.assertEqual(self.upload(n["id"], "big.bin", b"x" * 11).status_code, 413)
        self.assertEqual(self.upload("missing", "a.bin", b"x").status_code, 404)
        self.assertEqual(self.c.get(self.url("/attachments/..%2Fetc")).status_code in (400, 404), True)

    # ---- audio, tags, smart folders, locked notes, link previews

    def new_note(self, html=""):
        n = self.c.post(self.url("/notes"), json={}).json()
        if html:
            n = self.c.put(self.url(f"/notes/{n['id']}"), json={"html": html}).json()
        return n

    def test_audio_kind_is_decided_by_magic_bytes(self):
        n = self.new_note("<div>Memo</div>")
        webm = self.upload(n["id"], "Recording.webm", b"\x1aE\xdf\xa3" + b"\0" * 40, "audio/webm").json()
        self.assertEqual((webm["kind"], webm["mime"]), ("audio", "audio/webm"))
        wav = self.upload(n["id"], "a.wav", b"RIFF\0\0\0\0WAVEfmt " + b"\0" * 20, "audio/wav").json()
        self.assertEqual(wav["kind"], "audio")
        fake = self.upload(n["id"], "x.mp3", b"not really audio at all", "audio/mpeg").json()
        self.assertEqual(fake["kind"], "file")
        self.c.put(self.url(f"/notes/{n['id']}"), json={"html": f'<div>Memo</div><div><span class="hn-audio" data-hn-att="{webm["id"]}">Recording</span></div>'})
        summary = [x for x in self.c.get(self.url("/state")).json()["notes"] if x["id"] == n["id"]][0]
        self.assertTrue(summary["audio"])

    def test_tags_are_parsed_from_text(self):
        n = self.new_note('<div>Trip #Travel #family</div><div>see example.com/#anchor and C# &amp; #travel again</div><ul class="hn-checklist"><li data-checked="false">x</li></ul>')
        s = [x for x in self.c.get(self.url("/state")).json()["notes"] if x["id"] == n["id"]][0]
        self.assertEqual(s["tags"], ["travel", "family"])
        self.assertTrue(s["checklist"])

    def test_smart_folder_crud_and_validation(self):
        self.assertEqual(self.c.post(self.url("/smart-folders"), json={"name": "Empty", "rules": {}}).status_code, 400)
        r = self.c.post(self.url("/smart-folders"), json={"name": "Trips", "rules": {"tags": ["#Travel", "bad tag!", "travel"], "match": "all", "checklists": 1, "days": 30, "evil": True}})
        self.assertEqual(r.status_code, 200)
        sf = r.json()
        self.assertEqual(sf["rules"], {"tags": ["travel"], "match": "all", "checklists": True, "days": 30})
        self.assertEqual(self.c.get(self.url("/state")).json()["smart_folders"][0]["name"], "Trips")
        self.assertEqual(self.c.put(self.url(f"/smart-folders/{sf['id']}"), json={"name": "Travel"}).json()["name"], "Travel")
        self.assertEqual(self.c.delete(self.url(f"/smart-folders/{sf['id']}")).status_code, 200)
        self.assertEqual(self.c.get(self.url("/state")).json()["smart_folders"], [])

    def test_locked_note_stores_only_ciphertext(self):
        enc = {"iv": "AAAAAAAAAAAAAAAA", "ct": "c2VjcmV0Y2lwaGVydGV4dA=="}
        n = self.new_note("<div>Bank</div><div>account 1234</div>")
        # No password verifier yet -> refuse.
        self.assertEqual(self.c.put(self.url(f"/notes/{n['id']}"), json={"locked": True, "enc": enc, "title": "Bank"}).status_code, 400)
        lock = {"salt": "c2FsdHNhbHRzYWx0c2FsdA==", "iter": 600000, "check": enc}
        self.assertEqual(self.c.put(self.url("/lock"), json=lock).status_code, 200)
        self.assertEqual(self.c.put(self.url("/lock"), json={**lock, "iter": 10}).status_code, 400)
        r = self.c.put(self.url(f"/notes/{n['id']}"), json={"locked": True, "enc": enc, "title": "Bank"})
        self.assertEqual(r.status_code, 200)
        raw = json.loads((Path(self.tmp.name) / "notes" / f"{n['id']}.json").read_text())
        self.assertEqual(raw["html"], "")
        self.assertNotIn("1234", json.dumps(raw))
        st = self.c.get(self.url("/state")).json()
        self.assertTrue(st["lock_configured"])
        s = [x for x in st["notes"] if x["id"] == n["id"]][0]
        self.assertEqual((s["title"], s["snippet"], s["locked"]), ("Bank", "Locked", True))
        self.assertEqual(self.c.get(self.url("/search?q=1234")).json()["ids"], [])
        # Plaintext html is refused while locked; attachments too; password can't change.
        self.assertEqual(self.c.put(self.url(f"/notes/{n['id']}"), json={"html": "<div>leak</div>"}).status_code, 400)
        self.assertEqual(self.upload(n["id"], "a.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 8).status_code, 400)
        self.assertEqual(self.c.put(self.url("/lock"), json=lock).status_code, 409)
        self.assertEqual(self.c.put(self.url(f"/notes/{n['id']}"), json={"enc": {"iv": "x y", "ct": "z"}}).status_code, 400)
        # Blank-discard must never delete a locked note.
        self.assertFalse(self.c.delete(self.url(f"/notes/{n['id']}?if_empty=true")).json()["removed"])
        # Remove lock restores plaintext and bumps content.
        r = self.c.put(self.url(f"/notes/{n['id']}"), json={"locked": False, "html": "<div>Bank</div><div>account 1234</div>"}).json()
        self.assertFalse(r["locked"])
        self.assertNotIn("enc", r)
        self.assertIn("1234", r["html"])

    def test_locking_refuses_notes_with_attachments(self):
        n = self.new_note("<div>Pic</div>")
        att = self.upload(n["id"], "a.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 8).json()
        self.c.put(self.url(f"/notes/{n['id']}"), json={"html": f'<div>Pic</div><img data-hn-att="{att["id"]}">'})
        enc = {"iv": "AAAAAAAAAAAAAAAA", "ct": "AAAA"}
        self.c.put(self.url("/lock"), json={"salt": "c2FsdHNhbHRzYWx0c2FsdA==", "iter": 600000, "check": enc})
        self.assertEqual(self.c.put(self.url(f"/notes/{n['id']}"), json={"locked": True, "enc": enc}).status_code, 400)

    def test_link_preview_parse_and_private_refusal(self):
        meta = self.mod.parse_preview("https://www.example.com/a", """<html><head><title> Fallback </title>
            <meta property="og:title" content="Real   Title"><meta name="description" content="About it">
            </head></html>""")
        self.assertEqual(meta, {"url": "https://www.example.com/a", "title": "Real Title", "description": "About it", "site": "example.com"})
        self.assertEqual(self.mod.parse_preview("https://x.org/", "")["title"], "x.org")
        for bad in ("http://127.0.0.1/", "http://localhost:8080/", "http://10.0.0.5/", "http://169.254.169.254/latest", "file:///etc/passwd", "javascript:alert(1)"):
            self.assertEqual(self.c.post(self.url("/link-preview"), json={"url": bad}).status_code, 400, bad)

    def test_health_reports_plugin_version(self):
        import re as _re
        body = self.c.get(self.url("/health")).json()
        yaml_text = (Path(__file__).resolve().parent.parent / "plugin.yaml").read_text()
        version = _re.search(r"^version:\s*(\S+)", yaml_text, _re.M)
        assert version is not None
        self.assertEqual(body["version"], version.group(1))
        self.assertTrue(body["ok"])

    # ---- nested folders

    def test_nested_folder_routes(self):
        a = self.c.post(self.url("/folders"), json={"name": "School"}).json()
        b = self.c.post(self.url("/folders"), json={"name": "Math", "parent_id": a["id"]}).json()
        self.assertEqual(b["parent_id"], a["id"])
        folders = {f["id"]: f for f in self.c.get(self.url("/state")).json()["folders"]}
        self.assertIsNone(folders["notes"]["parent_id"])
        self.assertEqual(folders[b["id"]]["parent_id"], a["id"])
        self.assertEqual(self.c.post(self.url("/folders"), json={"name": "x", "parent_id": "notes"}).status_code, 400)
        r = self.c.put(self.url(f"/folders/{a['id']}"), json={"parent_id": b["id"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("subfolders", r.json()["detail"])
        self.assertEqual(self.c.put(self.url(f"/folders/{a['id']}"), json={}).status_code, 400)
        self.assertEqual(self.c.put(self.url(f"/folders/{b['id']}"), json={"parent_id": None}).json()["parent_id"], None)
        self.assertEqual(self.c.put(self.url(f"/folders/{b['id']}"), json={"parent_id": a["id"], "name": "Maths"}).json()["name"], "Maths")
        n = self.c.post(self.url("/notes"), json={"folder_id": b["id"], "html": "<div>x</div>"}).json()
        r = self.c.delete(self.url(f"/folders/{a['id']}")).json()
        self.assertEqual((r["folders_removed"], r["notes_trashed"]), (2, 1))
        state = self.c.get(self.url("/state")).json()
        self.assertEqual([f["id"] for f in state["folders"]], ["notes"])
        self.assertTrue(next(x for x in state["notes"] if x["id"] == n["id"])["deleted_at"])

    def test_legacy_folders_without_parent_id_still_load(self):
        Path(self.tmp.name, "folders.json").write_text(json.dumps([{"id": "f66b33ae2cf74332", "name": "Gabriel School", "created_at": 1.0}]))
        folders = self.c.get(self.url("/state")).json()["folders"]
        self.assertEqual(folders[1], {"id": "f66b33ae2cf74332", "name": "Gabriel School", "builtin": False, "parent_id": None})
        self.assertEqual(self.c.put(self.url("/folders/f66b33ae2cf74332"), json={"name": "Gabriel"}).status_code, 200)

    # ---- link preview pinning

    def test_link_preview_connects_to_the_vetted_address(self):
        url, headers, ext = self.mod.pinned_request_parts("https://Example.com:8443/a/b?q=1#frag", "93.184.215.14")
        self.assertEqual(url, "https://93.184.215.14:8443/a/b?q=1")
        self.assertEqual(headers, {"Host": "example.com:8443"})
        self.assertEqual(ext, {"sni_hostname": "example.com"})
        url, headers, ext = self.mod.pinned_request_parts("http://example.org", "2606:2800:21f:cb07:6820:80da:af6b:8b2c")
        self.assertEqual(url, "http://[2606:2800:21f:cb07:6820:80da:af6b:8b2c]/")
        self.assertEqual(ext, {})
        # A rebinding resolver that answers public then private is refused, because
        # one lookup decides and that address is the one used.
        import socket as _socket
        answers = iter(["93.184.215.14", "127.0.0.1"])
        real = _socket.getaddrinfo
        _socket.getaddrinfo = lambda host, *a, **k: [(2, 1, 6, "", (next(answers, "127.0.0.1"), 0))]
        try:
            self.assertEqual(self.mod.resolve_public("rebind.test"), "93.184.215.14")
            self.assertIsNone(self.mod.resolve_public("rebind.test"))
        finally:
            _socket.getaddrinfo = real
        mixed = lambda host, *a, **k: [(2, 1, 6, "", ("93.184.215.14", 0)), (2, 1, 6, "", ("10.0.0.2", 0))]
        _socket.getaddrinfo = mixed
        try:
            self.assertIsNone(self.mod.resolve_public("mixed.test"))
        finally:
            _socket.getaddrinfo = real


if __name__ == "__main__":
    unittest.main()
