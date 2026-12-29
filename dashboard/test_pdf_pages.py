"""PDF inline-view backend tests. Real poppler is used when installed; those cases skip otherwise."""
import base64
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))


def make_pdf(pages=2, w=612, h=792) -> bytes:
    """Minimal valid PDF with `pages` pages, each showing its number."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(pages))
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>")
    font = 3 + 2 * pages
    for i in range(pages):
        stream = f"BT /F1 72 Tf 100 600 Td (Page {i + 1}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] /Contents {4 + 2 * i} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = b"%PDF-1.4\n"
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


class PdfHelpersTest(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import pdf_pages
        self.p = importlib.reload(pdf_pages)

    def test_snap_width_and_pdfinfo_parsing(self):
        self.assertEqual([self.p.snap_width(x) for x in (None, 1, 400, 401, 1300, 9999, "x")], [1200, 400, 400, 800, 1600, 2000, 1200])
        info = self.p.parse_pdfinfo("Title: x\nPages:          3\nPage size:      595.276 x 841.89 pts (A4)\nPage rot:       90\n")
        self.assertEqual((info["pages"], round(info["width"]), round(info["height"])), (3, 842, 595))
        with self.assertRaises(self.p.PdfError) as ctx:
            self.p.parse_pdfinfo("Syntax Error: nope")
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(self.p.parse_pdfinfo("Pages: 9000\n")["pages"], self.p.MAX_PAGES)

    def test_missing_poppler_names_this_systems_install_command(self):
        for platform, name, want in (("darwin", "posix", "brew install"), ("linux", "posix", "poppler-utils"), ("win32", "nt", "winget install")):
            with patch.object(self.p.sys, "platform", platform), patch.object(self.p, "os", SimpleNamespace(name=name)):
                self.assertIn(want, self.p._missing_tool().detail)

    def test_prune_drops_oldest_over_budget(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for i in range(4):
                f = d / f"a-p{i}-w400.png"
                f.write_bytes(b"x" * 100)
                os.utime(f, (1000 + i, 1000 + i))
            self.assertEqual(self.p.prune(d, max_bytes=250), 2)
            self.assertEqual(sorted(x.name for x in d.glob("*.png")), ["a-p2-w400.png", "a-p3-w400.png"])

    def test_missing_renderer_is_503(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "a.bin"
            src.write_bytes(make_pdf(1))
            orig = self.p.find_tool
            self.p.find_tool = lambda name: None
            try:
                with self.assertRaises(self.p.PdfError) as ctx:
                    self.p.info(src)
                self.assertEqual(ctx.exception.status, 503)
            finally:
                self.p.find_tool = orig


class PdfApiTest(unittest.TestCase):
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

    def upload(self, name, data, ctype="application/pdf"):
        n = self.c.post(self.url("/notes"), json={}).json()
        att = self.c.post(self.url(f"/notes/{n['id']}/attachments"), files={"file": (name, data, ctype)}).json()
        return n, att

    def test_non_pdf_and_unknown_attachment(self):
        _, att = self.upload("notes.txt", b"hello", "text/plain")
        self.assertEqual(self.c.get(self.url(f"/attachments/{att['id']}/pdf")).status_code, 415)
        self.assertEqual(self.c.get(self.url("/attachments/deadbeef/pdf")).status_code, 404)
        self.assertEqual(self.c.get(self.url("/attachments/..%2Fx/pdf")).status_code, 404)

    @unittest.skipUnless(__import__("pdf_pages").find_tool("pdftoppm") and __import__("pdf_pages").find_tool("pdfinfo"), "poppler not installed")
    def test_info_render_cache_and_cleanup(self):
        n, att = self.upload("Lease.pdf", make_pdf(2))
        info = self.c.get(self.url(f"/attachments/{att['id']}/pdf")).json()
        self.assertEqual((info["pages"], info["width"], info["height"]), (2, 612.0, 792.0))
        r = self.c.get(self.url(f"/attachments/{att['id']}/pdf/pages/2?w=700"))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        png = base64.b64decode(body["data"])
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(body["width"], 800)                 # snapped up from 700
        self.assertAlmostEqual(body["height"], 800 * 792 / 612, delta=1.5)
        cache = Path(self.tmp.name) / "cache" / "pdf"
        self.assertEqual([p.name for p in cache.glob("*.png")], [f"{att['id']}-p2-w800.png"])
        self.assertEqual(base64.b64decode(self.c.get(self.url(f"/attachments/{att['id']}/pdf/pages/2?w=800")).json()["data"]), png)
        self.assertEqual(self.c.get(self.url(f"/attachments/{att['id']}/pdf/pages/3")).status_code, 404)
        self.assertEqual(self.c.get(self.url(f"/attachments/{att['id']}/pdf/pages/0")).status_code, 404)
        self.assertEqual(self.c.get(self.url(f"/attachments/{att['id']}/pdf/pages/1?w=99999")).status_code, 422)
        # Permanently deleting the note removes its rendered pages too.
        self.c.delete(self.url(f"/notes/{n['id']}"))
        self.c.delete(self.url(f"/notes/{n['id']}"))
        self.assertEqual(list(cache.glob("*.png")), [])

    @unittest.skipUnless(__import__("pdf_pages").find_tool("pdfinfo"), "poppler not installed")
    def test_damaged_pdf_is_422(self):
        _, att = self.upload("broken.pdf", b"%PDF-1.4\nnot really a pdf")
        self.assertEqual(self.c.get(self.url(f"/attachments/{att['id']}/pdf")).status_code, 422)


if __name__ == "__main__":
    unittest.main()
