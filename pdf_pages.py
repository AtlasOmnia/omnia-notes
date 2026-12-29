"""Render PDF attachment pages to PNG for inline viewing in a note.

Uses poppler's ``pdfinfo`` / ``pdftoppm`` command-line tools when they are
installed (see :func:`install_hint`). No Python dependency is added
to the plugin. Rendered pages are cached on disk next to the notes store and
are rebuilt on demand, so the cache is always safe to delete.

Every subprocess gets a list-form argv, a hard timeout and a bounded number of
concurrent runs; nothing here holds the notes store lock.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

MAX_PAGES = 500
WIDTHS = (400, 800, 1200, 1600, 2000)
INFO_TIMEOUT_S = 10.0
RENDER_TIMEOUT_S = 30.0
CACHE_MAX_BYTES = 256 * 1024 * 1024
_SEARCH_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
_WINDOWS_TOOLS = (  # where winget, Scoop and Chocolatey put them; a running Hermes keeps its old PATH
    ("LOCALAPPDATA", "Microsoft/WinGet/Links/{}.exe"),
    ("LOCALAPPDATA", "Microsoft/WinGet/Packages/*Poppler*/**/{}.exe"),
    ("USERPROFILE", "scoop/shims/{}.exe"),
    ("ProgramData", "chocolatey/bin/{}.exe"),
)
_slots = threading.BoundedSemaphore(2)
_info_cache: dict[tuple[str, int, int], dict] = {}
_info_lock = threading.Lock()


class PdfError(Exception):
    """status: 415 not a PDF, 422 unreadable/encrypted, 503 renderer missing, 404 bad page."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        for var, pattern in _WINDOWS_TOOLS:
            base = os.environ.get(var, "").strip()
            for p in Path(base).glob(pattern.format(name)) if base else ():
                return str(p)
        return None
    # launchd services often run with a minimal PATH that skips Homebrew.
    for d in _SEARCH_DIRS:
        p = Path(d) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def install_hint() -> str:
    """How to install poppler on this host."""
    if sys.platform == "darwin":
        return "brew install poppler"
    if os.name == "nt":
        return "winget install oschwartz10612.Poppler"
    return "install poppler-utils with your package manager"


def _missing_tool() -> PdfError:
    return PdfError(503, f"PDF preview needs poppler on the computer running Hermes ({install_hint()})")


def is_pdf(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError:
        return False
    return b"%PDF-" in head


def snap_width(requested: int | None) -> int:
    """Smallest supported width >= requested (so the cache stays small)."""
    try:
        want = int(requested or 1200)
    except (TypeError, ValueError):
        want = 1200
    for w in WIDTHS:
        if w >= want:
            return w
    return WIDTHS[-1]


def parse_pdfinfo(text: str) -> dict:
    pages = re.search(r"^Pages:\s+(\d+)", text, re.M)
    size = re.search(r"^Page size:\s+([\d.]+)\s+x\s+([\d.]+)", text, re.M)
    rot = re.search(r"^Page rot:\s+(\d+)", text, re.M)
    if not pages:
        raise PdfError(422, "couldn't read this PDF")
    w, h = (float(size.group(1)), float(size.group(2))) if size else (612.0, 792.0)
    if rot and int(rot.group(1)) % 180 == 90:
        w, h = h, w
    return {"pages": min(int(pages.group(1)), MAX_PAGES), "total_pages": int(pages.group(1)), "width": w, "height": h}


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    if not _slots.acquire(timeout=timeout):
        raise PdfError(503, "PDF renderer busy, try again")
    try:
        return subprocess.run(argv, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise PdfError(422, "PDF took too long to render") from None
    finally:
        _slots.release()


def info(path: Path) -> dict:
    if not is_pdf(path):
        raise PdfError(415, "not a PDF")
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _info_lock:
        if key in _info_cache:
            return dict(_info_cache[key])
    tool = find_tool("pdfinfo")
    if not tool:
        raise _missing_tool()
    proc = _run([tool, str(path)], INFO_TIMEOUT_S)
    if proc.returncode != 0:
        raise PdfError(422, "couldn't read this PDF (it may be password-protected or damaged)")
    out = parse_pdfinfo(proc.stdout.decode("utf-8", "replace"))
    with _info_lock:
        if len(_info_cache) > 512:
            _info_cache.clear()
        _info_cache[key] = out
    return dict(out)


def page_cache_path(cache_dir: Path, att_id: str, page: int, width: int) -> Path:
    return cache_dir / f"{att_id}-p{page}-w{width}.png"


def render_page(path: Path, att_id: str, page: int, width: int, cache_dir: Path) -> bytes:
    """PNG bytes for one page (1-based) at `width` pixels; cached on disk."""
    meta = info(path)
    if not isinstance(page, int) or page < 1 or page > meta["pages"]:
        raise PdfError(404, "page out of range")
    width = snap_width(width)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = page_cache_path(cache_dir, att_id, page, width)
    try:
        if target.stat().st_mtime_ns >= path.stat().st_mtime_ns:
            return target.read_bytes()
    except OSError:
        pass
    tool = find_tool("pdftoppm")
    if not tool:
        raise _missing_tool()
    with tempfile.TemporaryDirectory(dir=str(cache_dir), prefix=".render-") as tmp:
        prefix = Path(tmp) / "page"
        proc = _run([tool, "-png", "-f", str(page), "-l", str(page), "-scale-to-x", str(width),
                     "-scale-to-y", "-1", "-singlefile", str(path), str(prefix)], RENDER_TIMEOUT_S)
        out = prefix.with_suffix(".png")
        if proc.returncode != 0 or not out.is_file():
            raise PdfError(422, "couldn't render this page")
        data = out.read_bytes()
        try:
            os.replace(out, target)
        except PermissionError:  # Windows: another request is reading this page; it stays cached
            pass
    prune(cache_dir)
    return data


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return 0, 0


def prune(cache_dir: Path, max_bytes: int = CACHE_MAX_BYTES) -> int:
    """Drop the least recently written pages once the cache is over budget."""
    try:
        files = [(p, p.stat()) for p in cache_dir.glob("*.png")]
    except OSError:
        return 0
    total = sum(s.st_size for _, s in files)
    removed = 0
    for p, s in sorted(files, key=lambda f: f[1].st_mtime):
        if total <= max_bytes:
            break
        try:
            p.unlink()
            total -= s.st_size
            removed += 1
        except OSError:
            pass
    return removed


def forget(cache_dir: Path, att_id: str) -> None:
    for p in cache_dir.glob(f"{att_id}-p*-w*.png"):
        try:
            p.unlink()
        except OSError:
            pass
