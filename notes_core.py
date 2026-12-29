"""hermes-notes storage core, shared by the dashboard API and the agent tools.

No web-framework imports: errors are raised as :class:`NotesError` (an HTTP-ish
status + detail) and the dashboard router translates them. The dashboard
(``dashboard/plugin_api.py``) and the agent tools (``tools.py``) normally run in
*different processes*, so every read-modify-write runs under :func:`locked`,
which pairs a process-local RLock with an OS file lock on ``<store>/.lock``
(``flock`` on macOS and Linux, ``msvcrt.locking`` on Windows).

Model (mirrors Apple Notes):
  * folders.json  — user folders: [{id, name, created_at, parent_id}]. parent_id
    is null (top level) or another *user* folder; the built-in "Notes" folder
    never has children. Nesting depth is capped at MAX_FOLDER_DEPTH levels.
    Unknown/cyclic parents are treated as top level when read.
  * notes/<id>.json — {id, folder_id, html, pinned, created_at, updated_at,
                       deleted_at, rev}
  * attachments/<att>.json + attachments/<att>.bin — local images/files owned
    by one note. Bodies reference them as <img data-hn-att=ID> /
    <span class=hn-file data-hn-att=ID>. Attachments go with their note
    (permanent delete / purge); an attachment its note no longer references is
    marked ``orphaned_at`` and removed once it has stayed unreferenced for
    ORPHAN_GRACE_S (so editor undo can still bring it back).
  * history/<note>/<rev>.json — pre-edit snapshots taken before agent-tool
    edits (newest HISTORY_KEEP kept); removed with the note.
  * smart_folders.json, lock.json — see dashboard/plugin_api.py.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

DEFAULT_FOLDER_ID = "notes"
DEFAULT_FOLDER_NAME = "Notes"
TRASH_RETENTION_S = 30 * 24 * 3600
ORPHAN_GRACE_S = 24 * 3600
ORPHAN_SWEEP_INTERVAL_S = 600
MAX_HTML_BYTES = 2_000_000
MAX_FOLDER_NAME = 120
MAX_FOLDER_DEPTH = 5
SNIPPET_CHARS = 160
HISTORY_KEEP = 20
LOCK_TIMEOUT_S = 10.0
WINDOWS = os.name == "nt"
WINDOWS_RETRY_S = 3.0
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ATT_REF_RE = re.compile(r'data-hn-att="([A-Za-z0-9_-]{1,64})"')
_IMG_TAG_RE = re.compile(r'<img\b[^>]*data-hn-att="([A-Za-z0-9_-]{1,64})"', re.I)
_TAG_RE = re.compile(r"(?:^|(?<=\s))#([A-Za-z][A-Za-z0-9_-]{0,63})")

_UNSET = object()


class NotesError(Exception):
    """A request-level failure with an HTTP-style status and a detail payload."""

    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(detail if isinstance(detail, str) else str(detail))
        self.status = status
        self.detail = detail


# ---------------------------------------------------------------- storage --

def store_dir() -> Path:
    override = os.environ.get("HERMES_NOTES_DIR", "").strip()
    base = Path(override).expanduser() if override else Path.home() / ".hermes" / "hermes-notes"
    (base / "notes").mkdir(parents=True, exist_ok=True)
    return base


def try_lock_fd(fd: int) -> bool:
    """Take the exclusive cross-process lock on an open file, or return False if it is held."""
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            os.lseek(fd, 0, os.SEEK_SET)  # msvcrt locks from the current position
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except (BlockingIOError, PermissionError):
        return False
    return True


def lock_fd(fd: int) -> None:
    """Like :func:`try_lock_fd`, but wait for the lock."""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    while not try_lock_fd(fd):
        time.sleep(0.02)


def unlock_fd(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def patiently(action: Callable[[], Any]) -> Any:
    """Run a file operation. Windows refuses to open, replace or delete a file that another program
    (antivirus, OneDrive, a PDF render) has open, usually for a moment: retry briefly there."""
    deadline = time.monotonic() + WINDOWS_RETRY_S
    while True:
        try:
            return action()
        except PermissionError:
            if not WINDOWS or time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def replace_file(src: Any, dst: Any) -> None:
    patiently(lambda: os.replace(src, dst))


def remove_file(path: Path) -> None:
    """Delete a file; a missing one is fine."""
    patiently(lambda: path.unlink(missing_ok=True))


def read_json(path: Path) -> Any:
    """Parsed JSON, or None when the file is missing or not JSON.

    A file that exists but can't be read raises instead: treating it as empty would let the next
    save overwrite the folder list or the notes-lock settings.
    """
    try:
        raw = patiently(path.read_bytes)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise NotesError(503, "a notes file can't be read right now; try again") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        return None


_tlock = threading.RLock()
_flock_state = {"depth": 0, "fd": None}


@contextlib.contextmanager
def locked() -> Iterator[None]:
    """Exclusive store access across threads *and* processes (re-entrant per thread)."""
    with _tlock:
        if _flock_state["depth"] == 0:
            fd = os.open(str(store_dir() / ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            deadline = time.monotonic() + LOCK_TIMEOUT_S
            while True:
                try:
                    if try_lock_fd(fd):
                        break
                except OSError as exc:
                    os.close(fd)
                    raise NotesError(503, "notes store is busy; try again") from exc
                if time.monotonic() > deadline:
                    os.close(fd)
                    raise NotesError(503, "notes store is busy; try again")
                time.sleep(0.02)
            _flock_state["fd"] = fd
        _flock_state["depth"] += 1
        try:
            yield
        finally:
            _flock_state["depth"] -= 1
            if _flock_state["depth"] == 0:
                fd, _flock_state["fd"] = _flock_state["fd"], None
                try:
                    unlock_fd(fd)
                finally:
                    os.close(fd)


def atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        replace_file(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def now() -> float:
    return time.time()


def check_id(value: Any) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise NotesError(400, "invalid id")
    return value


def note_path(note_id: str) -> Path:
    return store_dir() / "notes" / f"{check_id(note_id)}.json"


def load_folders() -> list[dict]:
    data = read_json(store_dir() / "folders.json")
    if not isinstance(data, list):
        return []
    return [f for f in data if isinstance(f, dict) and _ID_RE.match(str(f.get("id", ""))) and f.get("id") != DEFAULT_FOLDER_ID]


def save_folders(folders: list[dict]) -> None:
    atomic_write(store_dir() / "folders.json", folders)


def load_note(note_id: str) -> dict | None:
    data = read_json(note_path(note_id))
    return data if isinstance(data, dict) else None


def save_note(note: dict) -> None:
    atomic_write(note_path(note["id"]), note)


def all_notes() -> list[dict]:
    notes = []
    for path in (store_dir() / "notes").glob("*.json"):
        if path.name.startswith(".tmp-"):
            continue
        try:
            data = read_json(path)
        except NotesError:
            continue
        if isinstance(data, dict) and _ID_RE.match(str(data.get("id", ""))):
            notes.append(data)
    return notes


def att_dir() -> Path:
    d = store_dir() / "attachments"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_att(att_id: str) -> dict | None:
    data = read_json(att_dir() / f"{check_id(att_id)}.json")
    return data if isinstance(data, dict) else None


def all_atts() -> list[dict]:
    out = []
    for path in att_dir().glob("*.json"):
        if path.name.startswith(".tmp-"):
            continue
        try:
            data = read_json(path)
        except NotesError:
            continue
        if isinstance(data, dict) and _ID_RE.match(str(data.get("id", ""))):
            out.append(data)
    return out


def pdf_cache_dir() -> Path:
    """Rendered PDF pages (rebuildable; see pdf_pages.py)."""
    return store_dir() / "cache" / "pdf"


def remove_att(att_id: str) -> None:
    # Data first: if it can't be deleted yet, the metadata stays so a later sweep retries.
    with contextlib.suppress(OSError):
        remove_file(att_dir() / f"{att_id}.bin")
        remove_file(att_dir() / f"{att_id}.json")
    for page in pdf_cache_dir().glob(f"{check_id(att_id)}-p*-w*.png"):
        try:
            page.unlink()
        except OSError:
            pass


def _history_dir(note_id: str) -> Path:
    return store_dir() / "history" / check_id(note_id)


def remove_note_files(note_id: str) -> None:
    """Permanently remove a note, its history and every attachment it owns."""
    remove_file(note_path(note_id))
    for att in all_atts():
        if att.get("note_id") == note_id:
            remove_att(att["id"])
    hdir = _history_dir(note_id)
    if hdir.is_dir():
        for p in hdir.glob("*"):
            remove_file(p)
        with contextlib.suppress(OSError):
            hdir.rmdir()


def att_refs(markup: str) -> list[str]:
    seen, out = set(), []
    for att_id in _ATT_REF_RE.findall(markup or ""):
        if att_id not in seen:
            seen.add(att_id)
            out.append(att_id)
    return out


def purge_expired(notes: list[dict]) -> list[dict]:
    cutoff = now() - TRASH_RETENTION_S
    kept = []
    for note in notes:
        deleted_at = note.get("deleted_at")
        if deleted_at and deleted_at < cutoff:
            remove_note_files(note["id"])
            continue
        kept.append(note)
    return kept


_last_sweep = {"at": 0.0, "store": None}


def sweep_orphan_attachments(notes: list[dict] | None = None, *, force: bool = False) -> int:
    """Mark attachments their note no longer references; delete ones unreferenced
    for longer than ORPHAN_GRACE_S. Attachments of locked notes are left alone
    (their body is ciphertext). Returns the number deleted. Caller holds locked()."""
    store = str(store_dir())
    ts = now()
    if not force and _last_sweep["store"] == store and ts - _last_sweep["at"] < ORPHAN_SWEEP_INTERVAL_S:
        return 0
    _last_sweep.update(at=ts, store=store)
    by_id = {n["id"]: n for n in (notes if notes is not None else all_notes())}
    removed = 0
    for att in all_atts():
        owner = by_id.get(att.get("note_id"))
        if owner is not None and owner.get("locked"):
            continue
        referenced = owner is not None and att["id"] in att_refs(owner.get("html", ""))
        if referenced:
            if att.get("orphaned_at"):
                att.pop("orphaned_at", None)
                atomic_write(att_dir() / f"{att['id']}.json", att)
            continue
        since = att.get("orphaned_at")
        if not isinstance(since, (int, float)):
            # Fresh uploads land before the body that references them is saved.
            since = max(float(att.get("created_at") or 0), ts) if owner is not None else ts
            att["orphaned_at"] = since
            atomic_write(att_dir() / f"{att['id']}.json", att)
        if ts - since >= ORPHAN_GRACE_S:
            remove_att(att["id"])
            removed += 1
    return removed


# ------------------------------------------------------------- text utils --

class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "br", "tr", "blockquote", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_lines(markup: str) -> list[str]:
    parser = _TextExtractor()
    try:
        parser.feed(markup or "")
        parser.close()
    except Exception:  # malformed markup should never break listing
        pass
    text = "".join(parser.parts).replace("\xa0", " ")
    return [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n") if line.strip()]


def extract_tags(lines: list[str]) -> list[str]:
    seen, out = set(), []
    for line in lines:
        for tag in _TAG_RE.findall(line):
            key = tag.lower()
            if key not in seen:
                seen.add(key)
                out.append(key)
    return out


def summarize(note: dict) -> dict:
    markup = note.get("html", "")
    locked_note = bool(note.get("locked"))
    lines = html_to_lines(markup)
    title = (str(note.get("locked_title") or "") if locked_note else (lines[0] if lines else ""))[:200]
    images = _IMG_TAG_RE.findall(markup or "")
    snippet = "Locked" if locked_note else " ".join(lines[1:])[:SNIPPET_CHARS]
    return {
        "id": note["id"],
        "folder_id": note.get("folder_id", DEFAULT_FOLDER_ID),
        "title": title,
        "snippet": snippet,
        "pinned": bool(note.get("pinned")),
        "created_at": note.get("created_at"),
        "updated_at": note.get("updated_at"),
        "deleted_at": note.get("deleted_at"),
        "rev": note.get("rev", 0),
        "attachments": len(att_refs(markup)),
        "thumb": images[0] if images else None,
        "tags": [] if locked_note else extract_tags(lines),
        "checklist": (not locked_note) and 'class="hn-checklist"' in (markup or ""),
        "audio": (not locked_note) and 'class="hn-audio"' in (markup or ""),
        "locked": locked_note,
    }


def search_ids(query: str) -> list[str]:
    needle = (query or "").strip().lower()
    if not needle:
        return []
    names = {a["id"]: str(a.get("filename", "")).lower() for a in all_atts()}
    ids = []
    for note in all_notes():
        if note.get("deleted_at") or note.get("locked"):
            continue
        markup = note.get("html", "")
        hay = "\n".join(html_to_lines(markup)).lower()
        if needle in hay or any(needle in names.get(a, "") for a in att_refs(markup)):
            ids.append(note["id"])
    return ids


# ---------------------------------------------------------------- folders --

def clean_folder_name(value: Any) -> str:
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(value or "")).strip()[:MAX_FOLDER_NAME]
    if not name:
        raise NotesError(400, "folder name required")
    return name


def parent_map(folders: list[dict]) -> dict[str, str | None]:
    """Effective parent of every user folder: unknown or cyclic parents -> None."""
    ids = {f["id"] for f in folders}
    raw = {f["id"]: (f.get("parent_id") if f.get("parent_id") in ids and f.get("parent_id") != f["id"] else None) for f in folders}
    out: dict[str, str | None] = {}
    for fid in raw:
        seen, cur, broken = {fid}, raw[fid], False
        while cur is not None:
            if cur in seen:
                broken = True
                break
            seen.add(cur)
            cur = raw.get(cur)
        out[fid] = None if broken else raw[fid]
    return out


def descendants(folder_id: str, parents: dict[str, str | None]) -> set[str]:
    children: dict[str | None, list[str]] = {}
    for fid, pid in parents.items():
        children.setdefault(pid, []).append(fid)
    out, stack = set(), list(children.get(folder_id, []))
    while stack:
        fid = stack.pop()
        if fid in out or fid == folder_id:
            continue
        out.add(fid)
        stack.extend(children.get(fid, []))
    return out


def depth_of(folder_id: str | None, parents: dict[str, str | None]) -> int:
    """1 for a top-level folder, 0 for None (the root)."""
    depth, cur, seen = 0, folder_id, set()
    while cur is not None and cur not in seen:
        seen.add(cur)
        depth += 1
        cur = parents.get(cur)
    return depth


def subtree_height(folder_id: str, parents: dict[str, str | None]) -> int:
    """Levels in the subtree rooted at folder_id (1 when it has no children)."""
    base = depth_of(folder_id, parents)
    return 1 + max((depth_of(d, parents) - base for d in descendants(folder_id, parents)), default=0)


def folder_ids() -> set[str]:
    return {DEFAULT_FOLDER_ID} | {f["id"] for f in load_folders()}


def folder_list() -> list[dict]:
    """Folders for clients: builtin first, then user folders with effective parent_id."""
    folders = load_folders()
    parents = parent_map(folders)
    return [{"id": DEFAULT_FOLDER_ID, "name": DEFAULT_FOLDER_NAME, "builtin": True, "parent_id": None}] + [
        {"id": f["id"], "name": f.get("name", ""), "builtin": False, "parent_id": parents.get(f["id"])} for f in folders
    ]


def folder_paths() -> dict[str, str]:
    """id -> 'Parent / Child' display path for every folder (builtin included)."""
    folders = load_folders()
    parents = parent_map(folders)
    names = {f["id"]: str(f.get("name", "")) for f in folders}
    out = {DEFAULT_FOLDER_ID: DEFAULT_FOLDER_NAME}
    for fid in names:
        chain, cur = [], fid
        while cur is not None:
            chain.append(names[cur])
            cur = parents.get(cur)
        out[fid] = " / ".join(reversed(chain))
    return out


def _check_parent(parent_id: Any, folders: list[dict]) -> str | None:
    if parent_id in (None, ""):
        return None
    if parent_id == DEFAULT_FOLDER_ID:
        raise NotesError(400, "the Notes folder can't contain subfolders")
    pid = check_id(parent_id)
    if pid not in {f["id"] for f in folders}:
        raise NotesError(400, "unknown parent folder")
    return pid


def create_folder(name: Any, parent_id: Any = None) -> dict:
    with locked():
        folders = load_folders()
        pid = _check_parent(parent_id, folders)
        if depth_of(pid, parent_map(folders)) + 1 > MAX_FOLDER_DEPTH:
            raise NotesError(400, f"folders can be nested at most {MAX_FOLDER_DEPTH} levels deep")
        folder = {"id": uuid.uuid4().hex[:16], "name": clean_folder_name(name), "created_at": now(), "parent_id": pid}
        folders.append(folder)
        save_folders(folders)
        return folder


def update_folder(folder_id: str, name: Any = _UNSET, parent_id: Any = _UNSET) -> dict:
    with locked():
        check_id(folder_id)
        if folder_id == DEFAULT_FOLDER_ID:
            raise NotesError(400, "the Notes folder can't be renamed or moved")
        folders = load_folders()
        folder = next((f for f in folders if f["id"] == folder_id), None)
        if folder is None:
            raise NotesError(404, "folder not found")
        if name is not _UNSET:
            folder["name"] = clean_folder_name(name)
        if parent_id is not _UNSET:
            pid = _check_parent(parent_id, folders)
            parents = parent_map(folders)
            if pid == folder_id or (pid is not None and pid in descendants(folder_id, parents)):
                raise NotesError(400, "a folder can't be moved into itself or one of its subfolders")
            if depth_of(pid, parents) + subtree_height(folder_id, parents) > MAX_FOLDER_DEPTH:
                raise NotesError(400, f"folders can be nested at most {MAX_FOLDER_DEPTH} levels deep")
            folder["parent_id"] = pid
        save_folders(folders)
        return folder


def delete_folder(folder_id: str) -> dict:
    """Delete a folder and all its subfolders; their notes go to Recently Deleted."""
    with locked():
        check_id(folder_id)
        if folder_id == DEFAULT_FOLDER_ID:
            raise NotesError(400, "cannot delete the default folder")
        folders = load_folders()
        if folder_id not in {f["id"] for f in folders}:
            raise NotesError(404, "folder not found")
        doomed = {folder_id} | descendants(folder_id, parent_map(folders))
        ts = now()
        trashed = 0
        for note in all_notes():
            if note.get("folder_id") in doomed:
                note["folder_id"] = DEFAULT_FOLDER_ID
                if not note.get("deleted_at"):
                    note["deleted_at"] = ts
                    trashed += 1
                note["pinned"] = False
                note["rev"] = int(note.get("rev", 0)) + 1
                save_note(note)
        save_folders([f for f in folders if f["id"] not in doomed])
        return {"ok": True, "folders_removed": len(doomed), "notes_trashed": trashed}


# ------------------------------------------------------------------ notes --

def _check_html(html: Any) -> str:
    if not isinstance(html, str) or len(html.encode("utf-8")) > MAX_HTML_BYTES:
        raise NotesError(400, "invalid html")
    return html


def create_note(folder_id: Any = None, html: Any = "", pinned: bool = False) -> dict:
    with locked():
        fid = str(folder_id or DEFAULT_FOLDER_ID)
        if fid not in folder_ids():
            fid = DEFAULT_FOLDER_ID
        html = _check_html(html or "")
        ts = now()
        note = {
            "id": uuid.uuid4().hex,
            "folder_id": fid,
            "html": html,
            "pinned": bool(pinned),
            "created_at": ts,
            "updated_at": ts,
            "deleted_at": None,
            "rev": 1,
        }
        save_note(note)
        return note


def snapshot(note: dict) -> None:
    """Keep a pre-edit copy (newest HISTORY_KEEP retained). Caller holds locked()."""
    hdir = _history_dir(note["id"])
    atomic_write(hdir / f"{int(note.get('rev', 0))}.json", {**note, "snapshot_at": now()})
    snaps = sorted((p for p in hdir.glob("*.json") if p.stem.isdigit()), key=lambda p: int(p.stem))
    for old in snaps[:-HISTORY_KEEP]:
        remove_file(old)


def history(note_id: str) -> list[dict]:
    hdir = _history_dir(note_id)
    out = []
    for p in sorted((p for p in hdir.glob("*.json") if p.stem.isdigit()), key=lambda p: -int(p.stem)) if hdir.is_dir() else []:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.append(data)
    return out


def update_note(note_id: str, payload: dict, *, apply_lock=None, keep_snapshot: bool = False) -> dict:
    """Partial update. ``base_rev`` detects a stale writer (409).

    ``apply_lock(note, payload) -> bool`` handles locked/enc payloads (dashboard only).
    ``keep_snapshot`` stores the pre-edit note in history when content changes.
    """
    with locked():
        note = load_note(check_id(note_id))
        if note is None:
            raise NotesError(404, "note not found")
        base_rev = payload.get("base_rev")
        if base_rev is not None and base_rev != note.get("rev"):
            raise NotesError(409, {"message": "stale revision", "note": note})
        before = dict(note)
        content_changed = False
        lock_change = "locked" in payload or "enc" in payload
        if lock_change:
            if apply_lock is None:
                raise NotesError(400, "lock changes are only possible in the Notes app")
            content_changed = apply_lock(note, payload)
        elif note.get("locked") and "html" in payload and payload["html"]:
            raise NotesError(400, "note is locked; send enc, not html")
        if "html" in payload and not note.get("locked") and not lock_change:
            html = _check_html(payload["html"])
            content_changed = html != note.get("html")
            note["html"] = html
        if "folder_id" in payload:
            fid = str(payload["folder_id"])
            if fid not in folder_ids():
                raise NotesError(400, "unknown folder")
            note["folder_id"] = fid
        if "pinned" in payload:
            note["pinned"] = bool(payload["pinned"])
        if content_changed:
            note["updated_at"] = now()
            if keep_snapshot:
                snapshot(before)
        note["rev"] = int(note.get("rev", 0)) + 1
        save_note(note)
        return note
