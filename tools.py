"""Agent tools for Omnia Notes: search, read, create, update notes; list/create folders.

The tools work on the same local store as the Desktop notebook (via
``notes_core``), under its cross-process lock, so the open app picks changes up
on its next poll. Deliberate limits:
  * no delete tool; notes are never removed or trashed from here;
  * locked notes expose only their title and can't be changed;
  * notes in Recently Deleted can be read but not changed;
  * ``replace`` and ``restore`` need the ``rev`` from a fresh read (a stale
    revision is refused), and ``replace`` refuses notes that hold attachments,
    because rewriting the body from Markdown would drop them;
  * every agent edit snapshots the previous version, and ``restore`` brings any
    snapshot back (also snapshotted, so a restore can be undone).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from . import notes_core as core
from .notes_markdown import html_to_markdown, markdown_to_html

TOOLSET = "hermes-notes"
MAX_TEXT_CHARS = 200_000
DEFAULT_READ_CHARS = 8_000
MAX_READ_CHARS = 40_000
MAX_LIMIT = 50
_ROUTE = (
    "These are Omnia Notes (the notebook inside Hermes Desktop), not Apple Notes. "
    "Use these whenever the user says notes, my notes, a note, Omnia Notes, Notes for Hermes, or Hermes Notes; "
    "use Apple Notes tools (notes_search/notes_read) only when the user explicitly says Apple Notes."
)


def _iso(ts: Any) -> str | None:
    if not isinstance(ts, (int, float)):
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _err(message: str, **extra) -> str:
    return json.dumps({"error": message, **extra}, ensure_ascii=False)


def _ok(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _str_arg(args: dict, key: str, limit: int = 500) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{key} must be a string of at most {limit} characters")
    return value.strip()


def _int_arg(args: dict, key: str, default: int, lo: int, hi: int) -> int:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return max(lo, min(hi, value))


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().casefold()


def resolve_folder(ref: str) -> str:
    """Folder id from an id, a 'Parent / Child' path, or a unique folder name."""
    paths = core.folder_paths()
    if ref in paths:
        return ref
    want = _norm(re.sub(r"\s*/\s*", " / ", ref))
    by_path = [fid for fid, p in paths.items() if _norm(p) == want]
    if len(by_path) == 1:
        return by_path[0]
    leaf = want.split(" / ")[-1]
    by_name = [fid for fid, p in paths.items() if _norm(p.split(" / ")[-1]) == leaf]
    if len(by_name) == 1 and " / " not in want:
        return by_name[0]
    if by_path or by_name:
        options = sorted(paths[f] for f in (by_path or by_name))
        raise LookupError(f"folder '{ref}' is ambiguous; use one of: " + "; ".join(options))
    raise LookupError(f"no folder named '{ref}'; call hermes_notes_folders to list or create folders")


def _summary(note: dict, paths: dict[str, str]) -> dict:
    s = core.summarize(note)
    return {
        "id": s["id"],
        "title": s["title"] or "(untitled)",
        "folder": paths.get(s["folder_id"], core.DEFAULT_FOLDER_NAME),
        "snippet": s["snippet"],
        "modified": _iso(s["updated_at"]),
        "pinned": s["pinned"],
        "locked": s["locked"],
        "tags": s["tags"],
        "rev": s["rev"],
    }


# ------------------------------------------------------------------ tools --

def hermes_notes_search(args: dict, **_: Any) -> str:
    try:
        query = _str_arg(args, "query", 200) or ""
        folder_ref = _str_arg(args, "folder", 300)
        tag = (_str_arg(args, "tag", 64) or "").lstrip("#").lower()
        limit = _int_arg(args, "limit", 10, 1, MAX_LIMIT)
        subfolders = args.get("include_subfolders", True) is not False
        with core.locked():
            paths = core.folder_paths()
            notes = [n for n in core.all_notes() if not n.get("deleted_at")]
            if folder_ref:
                fid = resolve_folder(folder_ref)
                scope = {fid}
                if subfolders and fid != core.DEFAULT_FOLDER_ID:
                    scope |= core.descendants(fid, core.parent_map(core.load_folders()))
                notes = [n for n in notes if n.get("folder_id", core.DEFAULT_FOLDER_ID) in scope]
            if query:
                hits = set(core.search_ids(query))
                title_hits = {n["id"] for n in notes if n.get("locked") and query.casefold() in str(n.get("locked_title", "")).casefold()}
                notes = [n for n in notes if n["id"] in hits or n["id"] in title_hits]
            notes.sort(key=lambda n: (not n.get("pinned"), -float(n.get("updated_at") or 0)))
            summaries = [_summary(n, paths) for n in notes]
        if tag:
            summaries = [s for s in summaries if tag in s["tags"]]
        return _ok({"total": len(summaries), "notes": summaries[:limit],
                    "note": "Use hermes_notes_read with an id for the full text."})
    except (ValueError, LookupError) as exc:
        return _err(str(exc))
    except core.NotesError as exc:
        return _err(str(exc))


def _read_payload(note: dict, max_chars: int) -> dict:
    paths = core.folder_paths()
    out = _summary(note, paths)
    out.pop("snippet", None)
    out["created"] = _iso(note.get("created_at"))
    out["in_recently_deleted"] = bool(note.get("deleted_at"))
    if note.get("locked"):
        out["text"] = None
        out["message"] = "This note is locked; only its title is available. Unlock it in the Notes app."
        return out
    text = html_to_markdown(note.get("html", ""))
    out["truncated"] = len(text) > max_chars
    out["text"] = text[:max_chars]
    atts = {a["id"]: a for a in core.all_atts() if a.get("note_id") == note["id"]}
    out["attachments"] = [
        {"filename": atts[a].get("filename"), "kind": atts[a].get("kind"), "size": atts[a].get("size")}
        for a in core.att_refs(note.get("html", "")) if a in atts
    ]
    out["history"] = [{"rev": h.get("rev"), "saved": _iso(h.get("snapshot_at"))} for h in core.history(note["id"])[:10]]
    return out


def hermes_notes_read(args: dict, **_: Any) -> str:
    try:
        note_id = core.check_id(_str_arg(args, "id", 64) or "")
        max_chars = _int_arg(args, "max_chars", DEFAULT_READ_CHARS, 1, MAX_READ_CHARS)
        with core.locked():
            note = core.load_note(note_id)
            if note is None:
                return _err("note not found")
            return _ok(_read_payload(note, max_chars))
    except ValueError as exc:
        return _err(str(exc))
    except core.NotesError as exc:
        return _err(str(exc))


def _text_arg(args: dict) -> str:
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"text is longer than {MAX_TEXT_CHARS} characters")
    return text


def hermes_notes_create(args: dict, **_: Any) -> str:
    try:
        text = _text_arg(args)
        folder_ref = _str_arg(args, "folder", 300)
        with core.locked():
            fid = resolve_folder(folder_ref) if folder_ref else core.DEFAULT_FOLDER_ID
            note = core.create_note(fid, markdown_to_html(text), pinned=bool(args.get("pinned")))
            return _ok({"created": True, **_summary(note, core.folder_paths())})
    except (ValueError, LookupError) as exc:
        return _err(str(exc))
    except core.NotesError as exc:
        return _err(str(exc))


def hermes_notes_update(args: dict, **_: Any) -> str:
    try:
        note_id = core.check_id(_str_arg(args, "id", 64) or "")
        mode = _str_arg(args, "mode", 20) or "append"
        if mode not in ("append", "replace", "restore", "none"):
            raise ValueError("mode must be append, replace, restore or none")
        base_rev = args.get("base_rev")
        if base_rev is not None and (isinstance(base_rev, bool) or not isinstance(base_rev, int)):
            raise ValueError("base_rev must be an integer")
        folder_ref = _str_arg(args, "folder", 300)
        with core.locked():
            note = core.load_note(note_id)
            if note is None:
                return _err("note not found")
            if note.get("locked"):
                return _err("this note is locked; it can only be changed in the Notes app")
            if note.get("deleted_at"):
                return _err("this note is in Recently Deleted; restore it in the Notes app first")
            if mode in ("replace", "restore") and base_rev is None:
                return _err(f"mode '{mode}' needs base_rev: read the note first and pass its rev")
            if base_rev is not None and base_rev != note.get("rev"):
                return _err("the note changed since you read it; read it again and retry",
                            current_rev=note.get("rev"))
            payload: dict = {"base_rev": note.get("rev")}
            if mode == "append":
                addition = markdown_to_html(_text_arg(args))
                payload["html"] = (note.get("html") or "") + addition
            elif mode == "replace":
                if core.att_refs(note.get("html", "")):
                    return _err("this note has attachments, which replace would drop; use mode 'append' "
                                "or ask the user to edit it in the Notes app")
                payload["html"] = markdown_to_html(_text_arg(args))
            elif mode == "restore":
                want = args.get("restore_rev")
                if isinstance(want, bool) or not isinstance(want, int):
                    return _err("restore needs restore_rev (from the note's history)")
                snap = next((h for h in core.history(note_id) if h.get("rev") == want), None)
                if snap is None:
                    return _err("no saved version with that rev", available=[h.get("rev") for h in core.history(note_id)])
                if snap.get("locked"):
                    return _err("that version was locked and can't be restored here")
                payload["html"] = snap.get("html", "")
            if folder_ref:
                payload["folder_id"] = resolve_folder(folder_ref)
            if "pinned" in args:
                payload["pinned"] = bool(args.get("pinned"))
            if len(payload) == 1:
                return _err("nothing to change")
            updated = core.update_note(note_id, payload, keep_snapshot=True)
            out = {"updated": True, "mode": mode, **_summary(updated, core.folder_paths())}
            if "html" in payload:
                out["previous_rev_saved"] = note.get("rev")
            return _ok(out)
    except (ValueError, LookupError) as exc:
        return _err(str(exc))
    except core.NotesError as exc:
        return _err(exc.detail["message"] if isinstance(exc.detail, dict) else str(exc))


def hermes_notes_folders(args: dict, **_: Any) -> str:
    try:
        action = _str_arg(args, "action", 20) or "list"
        if action not in ("list", "create"):
            raise ValueError("action must be list or create")
        with core.locked():
            if action == "create":
                name = _str_arg(args, "name", core.MAX_FOLDER_NAME)
                if not name:
                    raise ValueError("name is required to create a folder")
                parent_ref = _str_arg(args, "parent", 300)
                parent_id = resolve_folder(parent_ref) if parent_ref else None
                paths = core.folder_paths()
                siblings = [f for f in core.folder_list() if f["parent_id"] == parent_id and not f["builtin"]]
                if any(_norm(f["name"]) == _norm(name) for f in siblings):
                    return _err(f"a folder named '{name}' already exists there")
                folder = core.create_folder(name, parent_id)
                return _ok({"created": True, "id": folder["id"], "path": core.folder_paths()[folder["id"]],
                            "parent": paths.get(parent_id) if parent_id else None})
            live = [n for n in core.all_notes() if not n.get("deleted_at")]
            counts: dict[str, int] = {}
            for n in live:
                counts[n.get("folder_id", core.DEFAULT_FOLDER_ID)] = counts.get(n.get("folder_id", core.DEFAULT_FOLDER_ID), 0) + 1
            paths = core.folder_paths()
            folders = core.folder_list()
            parents = {f["id"]: f["parent_id"] for f in folders if not f["builtin"]}
            rows = [{"id": f["id"], "path": paths[f["id"]], "depth": core.depth_of(f["id"], parents) if not f["builtin"] else 1,
                     "notes": counts.get(f["id"], 0)} for f in folders]
            rows.sort(key=lambda r: (r["id"] != core.DEFAULT_FOLDER_ID, r["path"].casefold()))
            return _ok({"folders": rows, "max_depth": core.MAX_FOLDER_DEPTH})
    except (ValueError, LookupError) as exc:
        return _err(str(exc))
    except core.NotesError as exc:
        return _err(str(exc))


# ---------------------------------------------------------------- schemas --

_FOLDER_DESC = "Folder by path ('School / Math'), unique name, or id."

SCHEMAS = {
    "hermes_notes_search": {
        "name": "hermes_notes_search",
        "description": (
            "Find notes in Omnia Notes. Searches note text and attachment names (case-insensitive substring); "
            "with no query, lists notes (pinned first, newest first). Optional folder (includes its subfolders "
            "unless include_subfolders=false) and #tag filters. Returns id, title, folder path, snippet, rev. "
            "Read-only. " + _ROUTE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Text to find; omit to list."},
                "folder": {"type": "string", "description": _FOLDER_DESC},
                "include_subfolders": {"type": "boolean", "description": "Default true."},
                "tag": {"type": "string", "description": "Only notes with this #tag."},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "description": "Default 10."},
            },
            "additionalProperties": False,
        },
    },
    "hermes_notes_read": {
        "name": "hermes_notes_read",
        "description": (
            "Read one Omnia Notes note as Markdown by id (from hermes_notes_search). Returns title, folder path, "
            "text, rev (needed for replace/restore), attachments, and saved earlier versions. Locked notes return "
            "only their title. Read-only. " + _ROUTE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": MAX_READ_CHARS, "description": "Default 8000."},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    "hermes_notes_create": {
        "name": "hermes_notes_create",
        "description": (
            "Create a note in Omnia Notes when the user asks to write something down. text is Markdown-lite; "
            "its first line becomes the title (use '# Title'). Supports #/##/### headings, - bullets, 1. lists, "
            "- [ ] / - [x] checklists, > quotes, ``` code, **bold**, *italic*, ~~strike~~, [label](https://link), "
            "and #tags. Default folder is Notes. " + _ROUTE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Note content (Markdown-lite)."},
                "folder": {"type": "string", "description": _FOLDER_DESC + " Must already exist."},
                "pinned": {"type": "boolean"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    "hermes_notes_update": {
        "name": "hermes_notes_update",
        "description": (
            "Change an Omnia Notes note the user asked you to edit. mode 'append' (default) adds Markdown-lite text "
            "at the end and keeps everything else. 'replace' rewrites the whole body (read first; pass base_rev = "
            "the rev you read; refused for notes with attachments). 'restore' brings back a saved version "
            "(restore_rev from hermes_notes_read history; needs base_rev). 'none' only moves/pins. Optional folder "
            "moves the note; pinned pins/unpins. Every text change saves the previous version first. Locked notes "
            "and notes in Recently Deleted can't be changed; notes can't be deleted with this tool. " + _ROUTE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "mode": {"type": "string", "enum": ["append", "replace", "restore", "none"]},
                "text": {"type": "string", "description": "Markdown-lite, for append/replace."},
                "base_rev": {"type": "integer", "description": "rev from your latest read; required for replace/restore."},
                "restore_rev": {"type": "integer"},
                "folder": {"type": "string", "description": "Move to this folder. " + _FOLDER_DESC},
                "pinned": {"type": "boolean"},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
    },
    "hermes_notes_folders": {
        "name": "hermes_notes_folders",
        "description": (
            "List Omnia Notes folders (nested; each with its full path and note count), or create a folder or "
            "subfolder (action 'create' with name and optional parent). The built-in Notes folder can't have "
            f"subfolders; nesting is limited to {core.MAX_FOLDER_DEPTH} levels. " + _ROUTE
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "create"]},
                "name": {"type": "string"},
                "parent": {"type": "string", "description": "Parent folder. " + _FOLDER_DESC},
            },
            "additionalProperties": False,
        },
    },
}

HANDLERS = {
    "hermes_notes_search": hermes_notes_search,
    "hermes_notes_read": hermes_notes_read,
    "hermes_notes_create": hermes_notes_create,
    "hermes_notes_update": hermes_notes_update,
    "hermes_notes_folders": hermes_notes_folders,
}
