"""hermes-notes backend: a standalone, Apple-Notes-style notebook for Hermes Desktop.

Routes mount under /api/plugins/hermes-notes/. This plugin does NOT talk to
Apple Notes. Storage, folders (including nested subfolders) and note edits live
in ``../notes_core.py``, shared with the agent tools; this module is the HTTP
layer plus attachment upload, the notes lock, smart folders and link previews.

  * smart_folders.json — saved filters [{id, name, rules}] evaluated by the UI
    over note summaries (tags any/all, checklists, attachments, pinned, locked,
    folders, edited-within-days).
  * Locked notes are encrypted IN THE RENDERER (WebCrypto PBKDF2-SHA256 ->
    AES-256-GCM). The server stores only {enc:{iv, ct}}, a plaintext list title
    (as Apple Notes shows), and lock.json {salt, iter, check} — never the
    password or the key. A locked note's html is always empty.
  * /link-preview fetches a page the user explicitly pasted/requested, from this
    host only. The hostname is resolved once, every address must be public, and
    the connection is pinned to that vetted address (TLS still verifies the
    real hostname), so a DNS answer can't switch to a private address between
    the check and the fetch. Returns text metadata only.
  * "Notes" is the built-in default folder (id "notes"); "Recently Deleted" is
    the soft-delete view (deleted_at set). Deleting from Recently Deleted
    removes the file. Trashed notes older than 30 days are purged on read.
"""
from __future__ import annotations

import base64
import contextlib
import importlib.util
import ipaddress
import json
import os
import re
import socket
import sys
import tempfile
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile


def _load_core():
    # Dashboard plugin APIs are imported by file path (not as a package), so the
    # shared core is loaded the same way, under a private module name.
    name = "hermes_notes_core_dashboard"
    path = Path(__file__).resolve().parent.parent / "notes_core.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = _load_core()


def _load_pdf():
    name = "hermes_notes_pdf_dashboard"
    path = Path(__file__).resolve().parent.parent / "pdf_pages.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pdf = _load_pdf()


def _load_sibling(name, filename):
    path = Path(__file__).resolve().parent.parent / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


refs_mod = _load_sibling("hermes_notes_refs_dashboard", "notes_refs.py")
link = _load_sibling("hermes_notes_inbox_link_dashboard", "inbox_link.py")
refs = refs_mod.RefStore(core)
router = APIRouter()

DEFAULT_FOLDER_ID = core.DEFAULT_FOLDER_ID
MAX_HTML_BYTES = core.MAX_HTML_BYTES
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
_ID_RE = core._ID_RE
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$")
# Only formats Chromium renders natively are shown inline; everything else
# (HEIC, SVG, PDF, …) is a file chip. Kind is decided by magic bytes, not by
# the client-supplied content type.
_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)
_AUDIO_DECLARED = re.compile(r"^audio/[a-z0-9.+-]+$")
_B64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
MAX_SMART_FOLDERS = 100
MAX_ENC_CHARS = 3_000_000
PREVIEW_MAX_BYTES = 512 * 1024
PREVIEW_TIMEOUT_S = 6.0


@contextlib.contextmanager
def _http():
    """Translate core errors into HTTP errors."""
    try:
        yield
    except core.NotesError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


# ----------------------------------------------------------------- notes --

def plugin_version() -> str | None:
    """`version` from this package's plugin.yaml (what the desktop UI compares against)."""
    try:
        text = (Path(__file__).resolve().parent.parent / "plugin.yaml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^version:\s*["\']?([0-9][0-9.]*(?:-beta\.\d+)?)', text, re.M)
    return m.group(1) if m else None


FEATURES = {"report_refs": refs_mod.REFS_API, "annotations": 1, "typed_search": 1, "ask_draft": 1,
            "reconcile": 1, "store_scoped_holds": 1, "search_filters": 1, "restricted_refs": 1,
            # Fix round 2 (additive): purge needs the trashed membership's base_rev;
            # grantee writes limited to own memberships; explicit identity recovery.
            "purge_base_rev": 1, "membership_write_authority": 1, "store_identity_recovery": 1,
            # Typed search "ok" covers archived kept reports too; a counterpart that
            # cannot search them is reported "truncated" / archived_not_searched.
            "search_archived": 1}


@router.get("/health")
def health():
    # Additive keys only: old clients read ok/store/version.
    return {"ok": True, "store": str(core.store_dir()), "version": plugin_version(),
            "features": FEATURES, "inbox_bridge": link.status()}


# ------------------------------------------------------- report references --
# Notebook membership of canonical Inbox reports. Report bodies/files are read
# through the optional Inbox bridge with the Inbox's own admission at the
# canonical target, on every request. Nothing from the report is stored here
# except the canonical identity.
#
# Grant model: the Notes store is shared by every profile of one HOME, so a
# membership (folder, annotation, phase) is itself report metadata. EVERY read
# or mutation of a membership requires Inbox admission of the store that holds
# its report (request profile's own store, or its configured owner behind the
# owner's READER grant; device keys verified at that target). Callers without
# that admission see only a typed, content-free ``restricted`` row (never the
# annotation or folder) and cannot trash/restore/purge/annotate it.
#
# Write authority (REFS_API 2, fix round 2): the store OWNER (request profile ==
# the Inbox store's profile) may change every membership of its store; a routed
# profile admitted through the owner's READER grant may read them all but may
# change only memberships it placed itself (403 ``membership_write_denied``).
#
# Credentials: these routes never accept an Omnia Inbox DEVICE key (header
# ``X-Omnia-Device-Key`` or ``Authorization: OmniaDevice``). Devices use the Inbox
# namespace (``/v1/notebook``, ``/v1/items/{id}/notebook``); here such a request
# gets 403 ``device_key_not_accepted_on_notes`` (typed restricted rows in lists).
# Personal-note routes ignore the header, as before.

def _guard(request: Request, json_body: bool = True) -> None:
    origin = request.headers.get("origin")
    if origin == "null":
        raise HTTPException(status_code=403, detail={"code": "cross_origin_denied"})
    if origin:
        from urllib.parse import urlsplit
        parsed = urlsplit(origin)
        if (parsed.scheme, parsed.netloc) != (request.url.scheme, request.url.netloc):
            raise HTTPException(status_code=403, detail={"code": "cross_origin_denied"})
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(status_code=403, detail={"code": "cross_origin_denied"})
    if json_body and request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail={"code": "json_required"})


def _json_guard(request: Request) -> None:
    _guard(request)


def _plain_guard(request: Request) -> None:
    _guard(request, json_body=False)

# Dependencies run before body validation, so refusals are typed (403/415).
JSON_GUARD = [Depends(_json_guard)]
PLAIN_GUARD = [Depends(_plain_guard)]

_SKEW = {"code": "inbox_bridge_unavailable", "reason": "counterpart_incompatible"}


def _bridge():
    try:
        return link.load_bridge()
    except link.LinkUnavailable as exc:
        raise HTTPException(status_code=exc.status,
                            detail={"code": "inbox_bridge_unavailable", "reason": exc.code}) from None


DEVICE_KEY_REFUSED = {"code": "device_key_not_accepted_on_notes", "action": "use_inbox_namespace"}


def _device_key_supplied(request: Request) -> bool:
    if request.headers.getlist("x-omnia-device-key"):
        return True
    return any(a.lstrip().lower().startswith("omniadevice") for a in request.headers.getlist("authorization"))


def _scope(request: Request, profile_id=None):
    if _device_key_supplied(request):
        raise HTTPException(status_code=403, detail=dict(DEVICE_KEY_REFUSED))
    bridge = _bridge()  # contract shape (entry points) verified by the loader
    try:
        return bridge, bridge.open_scope(request, profile_id)
    except bridge.BridgeError as exc:
        if exc.code == "counterpart_incompatible":
            raise HTTPException(status_code=503, detail=dict(_SKEW)) from None
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from None


class _Admissions:
    """Per-request cache of Inbox admission per canonical store (profile id)."""

    def __init__(self, request: Request):
        self.request, self.cache = request, {}

    def get(self, profile_id):
        if profile_id not in self.cache:
            try:
                self.cache[profile_id] = _scope(self.request, profile_id)
            except HTTPException as exc:
                self.cache[profile_id] = exc
        return self.cache[profile_id]

    def admitted(self, profile_id):
        return not isinstance(self.get(profile_id), HTTPException)


def _restricted(ref, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    code = detail.get("reason") if detail.get("code") == "inbox_bridge_unavailable" else detail.get("code")
    return {"id": ref["id"], "inbox_profile_id": (ref.get("ref") or {}).get("inbox_profile_id"),
            "code": code or "inbox_admission_failed", "status": exc.status_code}


def _partition(request: Request, all_refs=None):
    """(admitted refs, restricted stubs). Never leaks annotation/folder of a
    membership whose report the caller cannot read."""
    admissions = _Admissions(request)
    visible, restricted = [], []
    with _http():
        all_refs = refs.list() if all_refs is None else all_refs
    for ref in all_refs:
        result = admissions.get((ref.get("ref") or {}).get("inbox_profile_id"))
        if isinstance(result, HTTPException):
            restricted.append(_restricted(ref, result))
        else:
            visible.append(ref)
    return visible, restricted, admissions


def _admitted_ref(request: Request, ref_id: str):
    """(bridge, scope, raw ref) or a typed admission error for this membership."""
    with _http():
        ref = refs.raw(ref_id)
    bridge, scope = _scope(request, (ref.get("ref") or {}).get("inbox_profile_id"))
    return bridge, scope, ref


def _body_dict(payload: Any) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail={"code": "invalid_json"})
    return payload


@router.get("/state")
def state(request: Request):
    """Folders + summaries of every note (bodies excluded).

    Report memberships: admitted ones in ``report_refs``, others as typed
    ``report_refs_restricted`` rows. GET never expires or releases memberships;
    trash expiry happens only in the admitted POST ``/report-refs/reconcile``.
    """
    with _http(), core.locked():
        notes = core.purge_expired(core.all_notes())
        core.sweep_orphan_attachments(notes)
        result = {
            "folders": core.folder_list(),
            "notes": [core.summarize(n) for n in notes],
            "smart_folders": _load_smart(),
            "lock_configured": _load_lock() is not None,
        }
    visible, restricted, _ = _partition(request)
    result["report_refs"] = visible
    result["report_refs_restricted"] = restricted
    return result


def _parse_instant(value, *, end=False):
    """ISO date/datetime (or epoch ns digits) -> epoch ns; None passes through."""
    if value is None or value == "":
        return None
    from datetime import datetime, timezone
    text = str(value).strip()
    try:
        if text.isdigit():
            return int(text)
        if len(text) == 10:
            day = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
            return int((day.timestamp() + (86400 if end else 0)) * 1e9) - (1 if end else 0)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1e9)
    except (ValueError, OverflowError):
        raise HTTPException(status_code=400, detail={"code": "invalid_filter"}) from None


@router.get("/search")
def search(request: Request, q: str = Query("", max_length=200), types: bool = Query(False),
           folder_id: str | None = Query(None, max_length=200), source: str | None = Query(None, max_length=200),
           job: str | None = Query(None, max_length=512), since: str | None = Query(None, max_length=64),
           until: str | None = Query(None, max_length=64)):
    """Old shape ``{ids}`` without ``types``. Typed search applies every filter on
    the SERVER over the complete result set (all pages of each admitted store):
    folder_id (notes and refs), source = report sender profile, job, since/until
    (ISO date/datetime; notes by updated_at, reports by delivery time). Report-only
    filters (source, job) exclude notes. Status is reported PER STORE."""
    since_ns, until_ns = _parse_instant(since), _parse_instant(until, end=True)
    with _http(), core.locked():
        ids = core.search_ids(q)
        if folder_id is not None or since_ns is not None or until_ns is not None or source or job:
            by_id = {n["id"]: n for n in core.all_notes()}

            def keep_note(note_id):
                note = by_id.get(note_id) or {}
                updated = int(float(note.get("updated_at") or 0) * 1e9)
                return ((folder_id is None or note.get("folder_id", core.DEFAULT_FOLDER_ID) == folder_id)
                        and not source and not job
                        and (since_ns is None or updated >= since_ns) and (until_ns is None or updated <= until_ns))
            ids = [i for i in ids if keep_note(i)]
    if not types:
        return {"ids": ids}
    results = [{"type": "note", "id": i} for i in ids]
    visible, _restricted_rows, admissions = _partition(request)
    live = [r for r in visible if not r.get("deleted_at") and r.get("phase") == "active"]
    profile_ids = sorted({(r.get("ref") or {}).get("inbox_profile_id") for r in live} - {None})
    # Stores the caller cannot read are reported too (their refs are never matched).
    denied = sorted({(r.get("ref") or {}).get("inbox_profile_id") for r in refs.list()
                     if not r.get("deleted_at")} - set(profile_ids) - {None})
    filters = {k: v for k, v in (("sender", source), ("job", job), ("since", since_ns), ("until", until_ns))
               if v is not None}
    stores, seen, matched_any = [], {r["id"] for r in results}, False
    for profile_id in profile_ids:
        _bridge_mod, scope = admissions.get(profile_id)
        try:
            report_ids, complete = scope.search_ids(q, filters)
            entry = {"inbox_profile_id": profile_id, "status": "ok" if complete else "truncated"}
            if "search_archived" not in getattr(_bridge_mod, "FEATURES", ()):
                # An older Inbox searches only non-archived items: never claim complete.
                entry = {"inbox_profile_id": profile_id, "status": "truncated", "code": "archived_not_searched"}
        except _bridge_mod.BridgeError as exc:
            report_ids, entry = [], {"inbox_profile_id": profile_id, "status": "unavailable", "code": exc.code}
        stores.append(entry)
        with _http():
            hits = refs.search(q, report_ids, profile_id, folder_id)
        for hit in hits:
            # Report-only filters: a ref matches only through its (filtered) report.
            if filters and "report" not in hit["matched"]:
                continue
            if hit["id"] not in seen:
                results.append(hit)
                seen.add(hit["id"])
                matched_any = True
    for profile_id in denied:
        exc = admissions.get(profile_id)
        stores.append({"inbox_profile_id": profile_id, "status": "unavailable",
                       "code": _restricted({"id": "", "ref": {"inbox_profile_id": profile_id}}, exc)["code"]
                       if isinstance(exc, HTTPException) else "unavailable"})
    statuses = {s["status"] for s in stores}
    overall = ("not_needed" if not stores else "ok" if statuses == {"ok"}
               else "unavailable" if statuses == {"unavailable"} else "partial")
    report_search = {"status": overall, "stores": stores}
    if overall == "unavailable" and len(stores) == 1 and "code" in stores[0]:
        report_search["code"] = stores[0]["code"]  # single-store shape kept for older clients
    return {"ids": ids, "results": results, "report_search": report_search, "report_matches": matched_any}


@router.get("/report-refs")
def list_report_refs(request: Request):
    visible, restricted, _ = _partition(request)
    return {"refs": visible, "restricted": restricted, "api": refs_mod.REFS_API}


SUMMARY_KEYS = ("title", "subject", "summary", "kind", "tags", "profile_name", "accepted_at", "completed_at",
                "source_kind", "job_id", "job_name")


@router.get("/report-refs/summaries")
def report_ref_summaries(request: Request):
    """List-row metadata for live memberships, resolved NOW with Inbox admission.

    Unauthorized/unavailable references return only their id and a typed code.
    """
    out = []
    with _http():
        live = [r for r in refs.list() if r.get("phase") == "active"]
    for profile_id in sorted({(r.get("ref") or {}).get("inbox_profile_id") for r in live} - {None}):
        group = [r for r in live if r["ref"].get("inbox_profile_id") == profile_id]
        try:
            bridge, scope = _scope(request, profile_id)
        except HTTPException as exc:
            code = _restricted(group[0], exc)["code"]
            out.extend({"id": r["id"], "available": False, "code": code} for r in group)
            continue
        for r in group:
            try:
                item = scope.detail(r["ref"]["item_id"])
            except bridge.BridgeError as exc:
                out.append({"id": r["id"], "available": False, "code": exc.code})
                continue
            if item.get("content_digest") != r["ref"].get("content_digest"):
                out.append({"id": r["id"], "available": False, "code": "edition_mismatch"})
                continue
            row = {k: item.get(k) for k in SUMMARY_KEYS}
            row.update(id=r["id"], available=True, sender_profile_name=(item.get("sender") or {}).get("profile_name"),
                       state=item.get("state"), attachment_count=len(item.get("attachments") or []),
                       retention=item.get("retention"), edition=item.get("edition"))
            out.append(row)
    return {"summaries": out, "trust": "untrusted_report_metadata"}


@router.post("/report-refs", dependencies=JSON_GUARD)
def keep_report(request: Request, payload: dict = Body(...)):
    """Keep an Inbox report in a notebook folder (idempotent per client_mutation_id)."""
    data = _body_dict(payload)
    if set(data) - {"item_id", "content_digest", "inbox_profile_id", "folder_id", "client_mutation_id"}:
        raise HTTPException(status_code=400, detail={"code": "unknown_field"})
    _bridge_mod, scope = _scope(request, data.get("inbox_profile_id"))
    with _http():
        ref, status = refs.keep(scope, item_id=data.get("item_id"), content_digest=data.get("content_digest"),
                                folder_id=data.get("folder_id"), client_mutation_id=data.get("client_mutation_id"))
    return {"ref": ref, "status": status, "inbox": scope.describe()}


@router.post("/report-refs/reconcile", dependencies=JSON_GUARD)
def reconcile_refs(request: Request, payload: dict = Body(default={})):
    """Admitted maintenance: adopt legacy holds, expire old trash, finish pending
    releases, restore missing holds, release this store's aged orphan holds."""
    data = _body_dict(payload)
    if set(data) - {"inbox_profile_id"}:
        raise HTTPException(status_code=400, detail={"code": "unknown_field"})
    bridge_mod, scope = _scope(request, data.get("inbox_profile_id"))
    with _http():
        try:
            return refs.reconcile(scope)
        except bridge_mod.BridgeError as exc:  # typed Inbox failure: nothing released; a bug surfaces as itself
            raise HTTPException(status_code=exc.status or 503, detail={"code": exc.code}) from None


@router.post("/report-refs/recover-identity", dependencies=JSON_GUARD)
def recover_store_identity(request: Request, payload: dict = Body(...)):
    """Explicit operator recovery of this Notes store's identity (lost
    ``refs/.store-id.json`` or a relocated copy). Re-binds ONLY an id that this
    store's own records carry, with an explicit confirmation; never moves or
    releases a hold. Requires Inbox admission as a store owner (not a routed
    reader, and the caller's own Inbox must be the store of this store's records
    carrying ``store_id``). Afterwards run ``/report-refs/reconcile``."""
    data = _body_dict(payload)
    if set(data) - {"store_id", "confirm"}:
        raise HTTPException(status_code=400, detail={"code": "unknown_field"})
    _bridge_mod, scope = _scope(request, None)
    if getattr(scope, "routed", True) is not False:
        raise HTTPException(status_code=403, detail={"code": "identity_recovery_requires_store_owner"})
    with _http():
        return refs.recover_identity(store_id=data.get("store_id"), confirm=data.get("confirm"),
                                     profile_id=scope.profile_id)


@router.get("/report-refs/{ref_id}")
def get_report_ref(ref_id: str, request: Request):
    _admitted_ref(request, ref_id)
    with _http():
        return refs.get(ref_id)


@router.put("/report-refs/{ref_id}", dependencies=JSON_GUARD)
def update_report_ref(ref_id: str, request: Request, payload: dict = Body(...)):
    data = _body_dict(payload)
    if set(data) - {"base_rev", "folder_id", "pinned"}:
        raise HTTPException(status_code=400, detail={"code": "unknown_field"})
    _bridge_mod, scope, _ref = _admitted_ref(request, ref_id)
    with _http():
        return refs.update(ref_id, data, port=scope)


@router.put("/report-refs/{ref_id}/annotation", dependencies=JSON_GUARD)
def annotate_report_ref(ref_id: str, request: Request, payload: dict = Body(...)):
    data = _body_dict(payload)
    if set(data) - {"base_rev", "text"}:
        raise HTTPException(status_code=400, detail={"code": "unknown_field"})
    _bridge_mod, scope, _ref = _admitted_ref(request, ref_id)
    with _http():
        return refs.annotate(ref_id, text=data.get("text"), base_rev=data.get("base_rev"), port=scope)


@router.delete("/report-refs/{ref_id}", dependencies=PLAIN_GUARD)
def delete_report_ref(ref_id: str, request: Request, base_rev: str | None = Query(None)):
    """First delete moves the membership to Recently Deleted (hold kept, restorable;
    ``base_rev`` optional). Deleting a trashed membership releases its Inbox hold
    and removes it: that permanent step REQUIRES the trashed membership's exact
    ``base_rev`` (428 ``base_rev_required``, 409 ``stale_revision`` /
    ``reference_not_trashed``), re-checked under the store lock with the release.
    Both need Inbox admission and write authority for the membership; a failed
    release stays visible as phase=releasing / pending=release_hold (retry with
    the same ``base_rev``). A non-integer ``base_rev`` is 400 ``invalid_base_rev``."""
    if base_rev is not None:
        if not re.fullmatch(r"-?[0-9]{1,18}", base_rev):
            raise HTTPException(status_code=400, detail={"code": "invalid_base_rev"})
        base_rev = int(base_rev)
    _bridge_mod, scope, current = _admitted_ref(request, ref_id)
    with _http():
        if not current.get("deleted_at") and current.get("phase") != "releasing":
            ref, _changed = refs.trash(ref_id, base_rev, port=scope)
            return {"ok": True, "permanent": False, "ref": ref}
        return {"ok": True, **refs.purge(ref_id, scope, base_rev=base_rev)}


@router.post("/report-refs/{ref_id}/restore", dependencies=PLAIN_GUARD)
def restore_report_ref(ref_id: str, request: Request):
    _bridge_mod, scope, _ref = _admitted_ref(request, ref_id)
    with _http():
        return refs.restore(ref_id, port=scope)


def _resolved(request: Request, ref_id: str):
    bridge, scope, ref = _admitted_ref(request, ref_id)
    triple = ref.get("ref") or {}
    try:
        item = scope.detail(triple.get("item_id"))
    except bridge.BridgeError as exc:
        code = {"not_found": "report_not_found", "item_deleted": "report_deleted"}.get(exc.code, exc.code)
        raise HTTPException(status_code=exc.status, detail={"code": code}) from None
    if item.get("content_digest") != triple.get("content_digest"):
        raise HTTPException(status_code=409, detail={"code": "edition_mismatch"})
    return bridge, scope, ref, item


@router.get("/report-refs/{ref_id}/report")
def read_report_ref(ref_id: str, request: Request):
    """The canonical report, resolved now through the admitted Inbox scope."""
    _bridge_mod, scope, ref, item = _resolved(request, ref_id)
    return {"ref": refs_mod.RefStore.public(ref), "report": item, "inbox": scope.describe(),
            "render": {"format": "markdown", "trust": "untrusted_report_body", "html": False}}


REPORT_ATTACHMENT_BYTES = 20 * 1024 * 1024


@router.get("/report-refs/{ref_id}/attachments/{attachment_id}")
def report_ref_attachment(ref_id: str, attachment_id: str, request: Request):
    """Inbox-owned attachment bytes, re-verified by the Inbox store (size + sha256)."""
    import hashlib
    bridge, scope, _ref, item = _resolved(request, ref_id)
    try:
        stream, meta = scope.open_attachment(item["id"], attachment_id)
    except bridge.BridgeError as exc:
        raise HTTPException(status_code=exc.status, detail={"code": exc.code}) from None
    with stream:
        if meta["size"] > REPORT_ATTACHMENT_BYTES:
            raise HTTPException(status_code=413, detail={"code": "attachment_too_large"})
        data = stream.read(meta["size"] + 1)
    if len(data) != meta["size"] or hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise HTTPException(status_code=503, detail={"code": "attachment_corrupt"})
    return {"id": attachment_id, "filename": meta["filename"], "mime": meta["mime"], "size": meta["size"],
            "sha256": meta["sha256"], "data_base64": base64.b64encode(data).decode("ascii"),
            "owner": "omnia-inbox"}


@router.post("/report-refs/{ref_id}/ask-draft", dependencies=JSON_GUARD)
def report_ref_ask_draft(ref_id: str, request: Request, payload: dict = Body(...)):
    """Stage-only draft bound to the exact kept edition and an explicit profile."""
    data = _body_dict(payload)
    if set(data) - {"profile", "content_digest", "include_annotation"}:
        raise HTTPException(status_code=400, detail={"code": "unknown_field"})
    bridge, scope, ref, item = _resolved(request, ref_id)
    annotation = (ref.get("annotation") or {}).get("text") if data.get("include_annotation") else None
    try:
        return bridge.ask_draft(item, target_profile=data.get("profile"), content_digest=data.get("content_digest"),
                                inbox_profile_id=scope.profile_id, annotation_text=annotation)
    except bridge.BridgeError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from None


@router.get("/notes/{note_id}")
async def get_note(note_id: str):
    with _http(), core.locked():
        note = core.load_note(core.check_id(note_id))
        if note is None:
            raise HTTPException(status_code=404, detail="note not found")
        return note


@router.post("/notes")
async def create_note(payload: dict = Body(default={})):
    with _http():
        return core.create_note(payload.get("folder_id"), payload.get("html") or "")


@router.put("/notes/{note_id}")
async def update_note(note_id: str, payload: dict = Body(...)):
    """Partial update. Pass ``base_rev`` to detect a stale writer (409)."""
    with _http():
        return core.update_note(note_id, payload, apply_lock=_apply_lock)


def _check_enc(enc: Any) -> dict:
    if not isinstance(enc, dict):
        raise HTTPException(status_code=400, detail="invalid enc")
    iv, ct = enc.get("iv"), enc.get("ct")
    for v, limit in ((iv, 64), (ct, MAX_ENC_CHARS)):
        if not isinstance(v, str) or not v or len(v) > limit or not _B64_RE.match(v):
            raise HTTPException(status_code=400, detail="invalid enc")
    return {"iv": iv, "ct": ct}


def _apply_lock(note: dict, payload: dict) -> bool:
    """Lock / re-encrypt / remove lock. Returns whether content changed."""
    want_locked = bool(payload.get("locked", note.get("locked")))
    if want_locked:
        if _load_lock() is None:
            raise HTTPException(status_code=400, detail="set a notes password first")
        if core.att_refs(note.get("html", "")) and not note.get("locked"):
            raise HTTPException(status_code=400, detail="remove attachments before locking this note")
        enc = _check_enc(payload.get("enc"))
        changed = enc != note.get("enc")
        note["enc"] = enc
        note["locked"] = True
        note["locked_title"] = str(payload.get("title") or note.get("locked_title") or "")[:200]
        note["html"] = ""
        return changed
    # Remove the lock: the client sends the decrypted html back.
    html = payload.get("html", "")
    if not isinstance(html, str) or len(html.encode("utf-8")) > MAX_HTML_BYTES:
        raise HTTPException(status_code=400, detail="invalid html")
    note["html"] = html
    for key in ("enc", "locked_title"):
        note.pop(key, None)
    note["locked"] = False
    return True


@router.delete("/notes/{note_id}")
async def delete_note(note_id: str, if_empty: bool = Query(False)):
    """First delete moves to Recently Deleted; deleting a trashed note removes it.

    ``if_empty=true`` discards a blank note outright (Apple Notes drops an
    untouched new note when you navigate away) and is a no-op otherwise.
    """
    with _http(), core.locked():
        note = core.load_note(core.check_id(note_id))
        if note is None:
            raise HTTPException(status_code=404, detail="note not found")
        markup = note.get("html", "")
        if if_empty:
            if note.get("locked") or core.html_to_lines(markup) or core.att_refs(markup):
                return {"ok": True, "removed": False}
            core.remove_note_files(note_id)
            return {"ok": True, "removed": True}
        if note.get("deleted_at"):
            core.remove_note_files(note_id)
            return {"ok": True, "permanent": True}
        note["deleted_at"] = core.now()
        note["pinned"] = False
        note["rev"] = int(note.get("rev", 0)) + 1
        core.save_note(note)
        return {"ok": True, "permanent": False}


@router.post("/notes/{note_id}/restore")
async def restore_note(note_id: str):
    with _http(), core.locked():
        note = core.load_note(core.check_id(note_id))
        if note is None:
            raise HTTPException(status_code=404, detail="note not found")
        note["deleted_at"] = None
        if note.get("folder_id") not in core.folder_ids():
            note["folder_id"] = DEFAULT_FOLDER_ID
        note["rev"] = int(note.get("rev", 0)) + 1
        core.save_note(note)
        return note


@router.post("/trash/empty")
def empty_trash(request: Request):
    with _http(), core.locked():
        removed = 0
        for note in core.all_notes():
            if note.get("deleted_at"):
                core.remove_note_files(note["id"])
                removed += 1
    # Trashed report memberships: only stores this request is ADMITTED to are
    # emptied (holds released, or left visibly pending). Others stay in Recently
    # Deleted untouched and are reported with a typed code.
    released, skipped, completed = [], [], 0
    with _http():
        trashed = [r for r in refs.list() if r.get("deleted_at")]
    for profile_id in sorted({(r.get("ref") or {}).get("inbox_profile_id") for r in trashed} - {None}):
        try:
            _bridge_mod, scope = _scope(request, profile_id)
        except HTTPException as exc:
            skipped.append({"inbox_profile_id": profile_id,
                            "code": _restricted({"id": "", "ref": {"inbox_profile_id": profile_id}}, exc)["code"]})
            continue
        with _http():
            completed += refs.complete_pending_releases(scope)
            released.extend(refs.empty_trash_for(scope))
    return {"ok": True, "removed": removed, "report_refs_removed": len(released) + completed,
            "report_refs_pending_release": sum(1 for r in released if not r["hold_released"]),
            "report_refs_skipped": skipped}


# --------------------------------------------------------------- folders --

@router.post("/folders")
async def create_folder(payload: dict = Body(...)):
    with _http():
        return core.create_folder(payload.get("name"), payload.get("parent_id"))


@router.put("/folders/{folder_id}")
async def update_folder(folder_id: str, payload: dict = Body(...)):
    """Rename (``name``) and/or move (``parent_id``: folder id, or null = top level)."""
    kwargs = {}
    if "name" in payload:
        kwargs["name"] = payload["name"]
    if "parent_id" in payload:
        kwargs["parent_id"] = payload["parent_id"]
    if not kwargs:
        raise HTTPException(status_code=400, detail="nothing to change")
    with _http():
        return core.update_folder(folder_id, **kwargs)


@router.delete("/folders/{folder_id}")
def delete_folder(folder_id: str, request: Request):
    """Deletes the folder and its subfolders; their notes move to Recently Deleted.

    Report memberships in them: those the caller may write (Inbox admission +
    write authority) follow their folder to Recently Deleted (holds kept). All
    others move to the built-in default folder only (never trashed; annotation
    and hold untouched; still restricted for this caller)."""
    with _http():
        candidates = {(r.get("ref") or {}).get("inbox_profile_id") for r in refs.list()} - {None}
    admissions = _Admissions(request)
    ports = {}
    for profile_id in candidates:
        result = admissions.get(profile_id)
        if not isinstance(result, HTTPException):
            ports[profile_id] = result[1]
    with _http():
        with core.locked():
            folders = core.load_folders()
            doomed = {folder_id} | core.descendants(folder_id, core.parent_map(folders))
            result = core.delete_folder(folder_id)
            trashed, moved = refs.trash_in_folders(doomed, ports)
            result["report_refs_trashed"] = trashed
            result["report_refs_moved"] = moved
        return result


# ----------------------------------------------------------- attachments --

def sniff_kind(head: bytes, declared: str) -> tuple[str, str]:
    """(kind, mime) for an upload: 'image' only for natively renderable formats."""
    for magic, mime in _IMAGE_MAGIC:
        if head.startswith(magic):
            return "image", mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "image/webp"
    declared = (declared or "").strip().lower()
    # Audio: container magic must match too, so a renamed file can't pose as one.
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "audio", "audio/webm"
    if head.startswith(b"OggS"):
        return "audio", "audio/ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio", "audio/wav"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio", "audio/mpeg"
    if head[4:8] == b"ftyp" and (head[8:11] == b"M4A" or _AUDIO_DECLARED.match(declared.split(";")[0].strip())):
        return "audio", "audio/mp4"
    return "file", declared if _MIME_RE.match(declared) and not declared.startswith("image/svg") else "application/octet-stream"


def clean_filename(name: str) -> str:
    base = re.split(r"[\\/]", str(name or ""))[-1]
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip().strip(".")
    return base[:180] or "attachment"


def _public_att(att: dict) -> dict:
    return {k: att.get(k) for k in ("id", "note_id", "filename", "mime", "kind", "size", "created_at")}


@router.post("/notes/{note_id}/attachments")
async def upload_attachment(note_id: str, file: UploadFile = File(...)):
    """Store one local image/file for a note. Nothing leaves this machine."""
    with _http():
        core.check_id(note_id)
    data = await file.read(MAX_ATTACHMENT_BYTES + 1)
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=413, detail="attachment larger than 25 MB")
    if not data:
        raise HTTPException(status_code=400, detail="empty attachment")
    with _http(), core.locked():
        note = core.load_note(note_id)
        if note is None:
            raise HTTPException(status_code=404, detail="note not found")
        if note.get("deleted_at"):
            raise HTTPException(status_code=400, detail="note is in Recently Deleted")
        if note.get("locked"):
            raise HTTPException(status_code=400, detail="locked notes can't hold attachments")
        kind, mime = sniff_kind(data[:16], file.content_type or "")
        att = {
            "id": uuid.uuid4().hex,
            "note_id": note_id,
            "filename": clean_filename(file.filename or ""),
            "mime": mime,
            "kind": kind,
            "size": len(data),
            "created_at": core.now(),
        }
        d = core.att_dir()
        fd, tmp = tempfile.mkstemp(dir=str(d), prefix=".tmp-", suffix=".bin")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, d / f"{att['id']}.bin")
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        core.atomic_write(d / f"{att['id']}.json", att)
        return _public_att(att)


@router.get("/attachments")
async def list_attachments():
    """Attachments still referenced by a live note (the Apple Notes browser)."""
    with _http(), core.locked():
        live = {n["id"]: n for n in core.all_notes() if not n.get("deleted_at")}
        refs = {nid: set(core.att_refs(n.get("html", ""))) for nid, n in live.items()}
        out = [
            _public_att(a) for a in core.all_atts()
            if a.get("note_id") in live and a.get("id") in refs[a["note_id"]]
        ]
        out.sort(key=lambda a: a.get("created_at") or 0, reverse=True)
        return {"attachments": out}


@router.get("/attachments/{att_id}")
async def get_attachment(att_id: str):
    """Metadata + base64 bytes (the desktop REST bridge is JSON-only)."""
    with _http(), core.locked():
        att = core.load_att(att_id)
        if att is None:
            raise HTTPException(status_code=404, detail="attachment not found")
        try:
            raw = (core.att_dir() / f"{att['id']}.bin").read_bytes()
        except OSError:
            raise HTTPException(status_code=404, detail="attachment data missing")
        return {**_public_att(att), "data": base64.b64encode(raw).decode("ascii")}


def _pdf_source(att_id: str) -> Path:
    """Path of a PDF attachment's bytes. Holds the store lock only for the lookup."""
    with _http(), core.locked():
        att = core.load_att(att_id)
        if att is None:
            raise HTTPException(status_code=404, detail="attachment not found")
        src = core.att_dir() / f"{att['id']}.bin"
    if not src.is_file():
        raise HTTPException(status_code=404, detail="attachment data missing")
    return src


@contextlib.contextmanager
def _pdf_http():
    try:
        yield
    except pdf.PdfError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


# Sync handlers: FastAPI runs them in its threadpool, so a slow render never
# blocks the event loop (and the request's profile scope is copied along).
@router.get("/attachments/{att_id}/pdf")
def pdf_info(att_id: str):
    """Page count and first-page size (points) for inline PDF viewing."""
    src = _pdf_source(att_id)
    with _pdf_http():
        return {"id": att_id, **pdf.info(src)}


@router.get("/attachments/{att_id}/pdf/pages/{page}")
def pdf_page(att_id: str, page: int, w: int = Query(1200, ge=100, le=4000)):
    """One rendered page as base64 PNG (the desktop REST bridge is JSON-only)."""
    src = _pdf_source(att_id)
    with _pdf_http():
        data = pdf.render_page(src, att_id, page, w, core.pdf_cache_dir())
    width, height = pdf.png_size(data)
    return {"id": att_id, "page": page, "mime": "image/png", "width": width, "height": height,
            "data": base64.b64encode(data).decode("ascii")}


# ----------------------------------------------------------- notes lock --

def _load_lock() -> dict | None:
    try:
        data = json.loads((core.store_dir() / "lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("salt") else None


@router.get("/lock")
async def get_lock():
    """KDF parameters + an encrypted check value. Holds no password or key."""
    with _http(), core.locked():
        return {"lock": _load_lock()}


@router.put("/lock")
async def set_lock(payload: dict = Body(...)):
    """Set the notebook password verifier. Refused while any note is locked
    (changing it would orphan their ciphertext)."""
    with _http(), core.locked():
        salt, iterations = payload.get("salt"), payload.get("iter")
        if not isinstance(salt, str) or not _B64_RE.match(salt) or not (16 <= len(salt) <= 64):
            raise HTTPException(status_code=400, detail="invalid salt")
        if not isinstance(iterations, int) or not (200_000 <= iterations <= 5_000_000):
            raise HTTPException(status_code=400, detail="invalid iterations")
        check = _check_enc(payload.get("check"))
        if _load_lock() is not None and any(n.get("locked") for n in core.all_notes()):
            raise HTTPException(status_code=409, detail="unlock or remove the lock from all notes first")
        data = {"salt": salt, "iter": iterations, "check": check, "created_at": core.now()}
        core.atomic_write(core.store_dir() / "lock.json", data)
        return {"lock": data}


# -------------------------------------------------------- smart folders --

_SMART_BOOL_RULES = ("attachments", "checklists", "pinned", "locked", "audio")


def _load_smart() -> list[dict]:
    try:
        data = json.loads((core.store_dir() / "smart_folders.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f for f in data if isinstance(f, dict) and _ID_RE.match(str(f.get("id", "")))] if isinstance(data, list) else []


def clean_rules(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    tags = []
    for t in raw.get("tags") or []:
        t = str(t).strip().lstrip("#").lower()
        if re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", t) and t not in tags:
            tags.append(t)
    rules: dict = {"tags": tags[:50], "match": "all" if raw.get("match") == "all" else "any"}
    for key in _SMART_BOOL_RULES:
        if raw.get(key):
            rules[key] = True
    folders = [str(f) for f in (raw.get("folders") or []) if _ID_RE.match(str(f))]
    if folders:
        rules["folders"] = folders[:50]
    days = raw.get("days")
    if isinstance(days, int) and 0 < days <= 3650:
        rules["days"] = days
    if not tags and len(rules) == 2:
        raise HTTPException(status_code=400, detail="a smart folder needs at least one filter")
    return rules


@router.post("/smart-folders")
async def create_smart(payload: dict = Body(...)):
    with _http(), core.locked():
        items = _load_smart()
        if len(items) >= MAX_SMART_FOLDERS:
            raise HTTPException(status_code=400, detail="too many smart folders")
        item = {"id": "s" + uuid.uuid4().hex[:15], "name": core.clean_folder_name(payload.get("name")),
                "rules": clean_rules(payload.get("rules")), "created_at": core.now()}
        items.append(item)
        core.atomic_write(core.store_dir() / "smart_folders.json", items)
        return item


@router.put("/smart-folders/{sid}")
async def update_smart(sid: str, payload: dict = Body(...)):
    with _http(), core.locked():
        core.check_id(sid)
        items = _load_smart()
        for item in items:
            if item["id"] == sid:
                if "name" in payload:
                    item["name"] = core.clean_folder_name(payload.get("name"))
                if "rules" in payload:
                    item["rules"] = clean_rules(payload.get("rules"))
                core.atomic_write(core.store_dir() / "smart_folders.json", items)
                return item
        raise HTTPException(status_code=404, detail="smart folder not found")


@router.delete("/smart-folders/{sid}")
async def delete_smart(sid: str):
    """Deleting a smart folder never touches notes."""
    with _http(), core.locked():
        core.check_id(sid)
        items = _load_smart()
        remaining = [i for i in items if i["id"] != sid]
        if len(remaining) == len(items):
            raise HTTPException(status_code=404, detail="smart folder not found")
        core.atomic_write(core.store_dir() / "smart_folders.json", remaining)
        return {"ok": True}


# --------------------------------------------------------- link preview --

class _MetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and "content" in a and key not in self.meta:
                self.meta[key] = a["content"]
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title and len(self.title) < 400:
            self.title += data


def resolve_public(host: str) -> str | None:
    """A vetted address for ``host``: None unless EVERY address it resolves to is public."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if not infos:
        return None
    addrs = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        except ValueError:
            return None
        if not ip.is_global or ip.is_multicast:
            return None
        addrs.append(ip)
    return str(next((ip for ip in addrs if ip.version == 4), addrs[0]))


def _public_host(host: str) -> bool:
    return resolve_public(host) is not None


def pinned_request_parts(url: str, ip: str) -> tuple[str, dict, dict]:
    """(url-with-ip, headers, extensions) that connect to ``ip`` while keeping
    the original Host header and TLS server name (certificate still checked)."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    ip_host = f"[{ip}]" if ":" in ip else ip
    host_header = (f"[{host}]" if ":" in host else host) + port
    pinned = urlunsplit((parts.scheme, ip_host + port, parts.path or "/", parts.query, ""))
    ext = {"sni_hostname": host} if parts.scheme.lower() == "https" else {}
    return pinned, {"Host": host_header}, ext


def parse_preview(url: str, markup: str) -> dict:
    parser = _MetaParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        pass
    m = parser.meta
    clean = lambda v, n: re.sub(r"\s+", " ", v or "").strip()[:n]
    from urllib.parse import urlsplit
    site = clean(m.get("og:site_name") or urlsplit(url).hostname or "", 80)
    if site.startswith("www."):
        site = site[4:]
    return {
        "url": url,
        "title": clean(m.get("og:title") or m.get("twitter:title") or parser.title, 200) or site,
        "description": clean(m.get("og:description") or m.get("twitter:description") or m.get("description"), 300),
        "site": site,
    }


@router.post("/link-preview")
async def link_preview(payload: dict = Body(...)):
    import httpx
    from urllib.parse import urljoin, urlsplit

    url = str(payload.get("url") or "").strip()
    if len(url) > 2048 or not re.match(r"^https?://", url, re.I):
        raise HTTPException(status_code=400, detail="only http(s) links can be previewed")
    headers = {"User-Agent": "Mozilla/5.0 (HermesNotes link preview)", "Accept": "text/html"}
    async with httpx.AsyncClient(timeout=PREVIEW_TIMEOUT_S, follow_redirects=False, headers=headers, trust_env=False) as client:
        for _ in range(4):
            host = urlsplit(url).hostname or ""
            ip = resolve_public(host) if host else None
            if ip is None:
                raise HTTPException(status_code=400, detail="that address is on a private network")
            target, extra_headers, extensions = pinned_request_parts(url, ip)
            try:
                request = client.build_request("GET", target, headers=extra_headers, extensions=extensions)
                resp = await client.send(request, stream=True)
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=502, detail=f"couldn't reach site: {type(exc).__name__}")
            try:
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                    url = urljoin(url, resp.headers["location"])
                    if not re.match(r"^https?://", url, re.I):
                        raise HTTPException(status_code=400, detail="unsupported redirect")
                    continue
                if resp.status_code >= 400:
                    raise HTTPException(status_code=502, detail=f"site answered {resp.status_code}")
                if "html" not in resp.headers.get("content-type", "").lower():
                    return parse_preview(url, "")
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) >= PREVIEW_MAX_BYTES:
                        break
                return parse_preview(url, body.decode(resp.encoding or "utf-8", errors="replace"))
            except httpx.HTTPError as exc:
                raise HTTPException(status_code=502, detail=f"couldn't reach site: {type(exc).__name__}")
            finally:
                await resp.aclose()
    raise HTTPException(status_code=502, detail="too many redirects")
