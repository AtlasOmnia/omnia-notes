"""Notebook references to canonical Inbox reports (REFS_API 2).

A reference is notebook MEMBERSHIP, not a copy: it stores only the canonical
identity ``{inbox_profile_id, item_id, content_digest}``, its folder and a
separately versioned plain-text annotation. No report text (not even the
title) is stored, so a client authorized for Notes but not for the Inbox never
sees report content; titles come from an admitted summaries/report read. Report bodies and files stay in the Inbox and are resolved through
an admitted Inbox scope (the ``port``) on every read.

Records live in ``<store>/refs/<id>.json`` (never under ``notes/``), so old
clients, note search and the orphan-attachment sweeper never see them.

Store identity (REFS_API 2): every Notes store has a persisted random id in
``refs/.store-id.json`` bound to the store's resolved path. Holds are placed
under ``hermes-notes-<store id>``, so a store reconciles and releases ONLY its
own holds; two stores (another HOME, a test store, a restored copy) can never
release each other's holds. Every record also carries its ``store_id``.
Fail-closed cases (no intent written, nothing released; reads unaffected):
  - corrupt identity: 503 ``notes_store_identity_corrupt``;
  - copied/relocated store (identity path != current path): 409
    ``notes_store_relocated``;
  - identity file MISSING while records prove one existed (a record with a
    ``store_id`` or a REFS_API-2 record): 503 ``notes_store_identity_missing``
    naming the recorded store ids. A new id is minted only for a store that
    never had one (empty, or legacy v1 records only).
  - a record whose ``store_id`` is another store's (partial restore / merge):
    409 ``reference_store_mismatch``; never re-held, released or purged here.
Recovery is explicit and bounded (``recover_identity``): re-bind an id that this
store's own records carry, with an operator confirmation. No hold is moved.

Membership writes (move/pin, annotate, trash, restore, purge) need an admitted
port for the report's store AND write authority: the store owner (a port that
is not ``routed``) may change every membership of its store; a routed reader
grantee only memberships it placed (``placed_by_profile``; for older records
the Inbox hold's attribution, never the caller's claim). Otherwise 403
``membership_write_denied``.

Two-store protocol (Inbox hold <-> Notes ref), fail-safe toward RETENTION:
  keep:    write ref phase=pending_hold -> place Inbox hold (idempotent)
           -> phase=active.
  trash:   deleted_at set; the hold stays, so restore can never dangle.
  purge:   (admitted, client: exact ``base_rev`` of the TRASHED membership,
           checked under the store lock together with the release)
           phase=releasing -> release THIS ref's hold -> delete ref file. A
           failed release leaves the ref VISIBLE in Recently Deleted as
           phase=releasing, pending=release_hold; a retry needs the same rev.
  reconcile (store owner only; a routed reader gets 403): legacy holds adopted, expired trash released,
           pending -> retry hold (abandon only on a definitive 404/410/409);
           releasing -> retry release; dangling refs (report deleted) are
           reported unresolved; own holds with no ref file on disk (by
           filename, so corrupt records still count) older than a grace
           period -> release. Any transient failure leaves state as-is:
           a lingering hold is safe, a dangling reference is not.
Holds are per reference (hold_id = ref id), so releasing one membership never
releases a hold another valid reference still needs.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any

REFS_API = 2
LEGACY_HOLDER = "hermes-notes"  # pre-REFS_API-2 unscoped holder: adopted, never placed
HOLDER_PREFIX = "hermes-notes-"
IDENTITY_FILE = ".store-id.json"
REF_ID_RE = re.compile(r"^r[a-f0-9]{32}$")
STORE_ID_RE = re.compile(r"^[a-f0-9]{32}$")
ITEM_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
PROFILE_ID_RE = re.compile(r"^[a-f0-9]{32}$")
MUTATION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
MAX_ANNOTATION_CHARS = 20_000
ORPHAN_HOLD_GRACE_S = 3600
DEFINITIVE = {404, 409, 410}


def _err(core, status, code, current=None):
    detail = {"code": code}
    if current is not None:
        detail["current"] = current
    return core.NotesError(status, detail)


class RefStore:
    def __init__(self, core):
        self.core = core

    # ------------------------------------------------------------ storage --
    def dir(self):
        d = self.core.store_dir() / "refs"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _path(self, ref_id):
        if not isinstance(ref_id, str) or not REF_ID_RE.match(ref_id):
            raise _err(self.core, 404, "reference_not_found")
        return self.dir() / f"{ref_id}.json"

    def load(self, ref_id):
        try:
            data = json.loads(self._path(ref_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("id") == ref_id else None

    def _require(self, ref_id, *, mutable=False):
        ref = self.load(ref_id)
        if ref is None:
            raise _err(self.core, 404, "reference_not_found")
        if mutable and ref.get("phase") == "releasing":
            # Permanent removal already started; only reconcile/purge may finish it.
            raise _err(self.core, 409, "reference_releasing", self.public(ref))
        return ref

    def save(self, ref):
        self.core.atomic_write(self._path(ref["id"]), ref)

    def all(self):
        out = []
        for path in self.dir().glob("*.json"):
            if path.name.startswith(".tmp-") or path.name == IDENTITY_FILE:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and REF_ID_RE.match(str(data.get("id", ""))) and path.stem == data["id"]:
                out.append(data)
        return out

    def ids_on_disk(self):
        """Every ref id with a file, including unreadable ones (conservative)."""
        return {p.stem for p in self.dir().glob("*.json") if REF_ID_RE.match(p.stem)}

    # ----------------------------------------------------------- identity --
    def _current_path(self):
        return str(self.core.store_dir().resolve())

    def _read_identity(self):
        """(state, data): state is 'missing', 'corrupt', 'relocated' or 'ok'."""
        path = self.dir() / IDENTITY_FILE
        if not (path.exists() or path.is_symlink()):
            return "missing", None
        try:
            if path.is_symlink():
                raise ValueError()
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not STORE_ID_RE.match(str(data.get("store_id", ""))) \
                    or not isinstance(data.get("path"), str):
                raise ValueError()
        except (OSError, ValueError):
            return "corrupt", None
        return ("ok" if data["path"] == self._current_path() else "relocated"), data

    def recorded_store_ids(self):
        """(store ids recorded in this store's records, whether any record proves an
        identity existed). Unreadable records are skipped (they prove nothing)."""
        ids, proven = set(), False
        for ref in self.all():
            sid = ref.get("store_id")
            if isinstance(sid, str) and STORE_ID_RE.match(sid):
                ids.add(sid)
                proven = True
            elif isinstance(ref.get("v"), int) and ref["v"] >= REFS_API:
                proven = True  # REFS_API-2 records only ever existed under an identity
        return ids, proven

    def identity(self):
        """This store's persisted id. Creates it once for a store that never had
        one; never re-creates a corrupt or LOST one; refuses a relocated copy."""
        core = self.core
        with core.locked():
            state, data = self._read_identity()
            if state == "corrupt":
                raise _err(core, 503, "notes_store_identity_corrupt")
            if state == "relocated":
                raise _err(core, 409, "notes_store_relocated",
                           {"store_id": data["store_id"], "action": "restore_original_path_or_recover_identity"})
            if state == "ok":
                return data["store_id"]
            ids, proven = self.recorded_store_ids()
            if proven:
                raise _err(core, 503, "notes_store_identity_missing",
                           {"store_ids": sorted(ids), "action": "restore_identity_file_or_recover_identity"})
            data = {"store_id": uuid.uuid4().hex, "path": self._current_path(), "created_at": core.now(),
                    "pre_identity_refs": bool(self.ids_on_disk())}
            core.atomic_write(self.dir() / IDENTITY_FILE, data)
            return data["store_id"]

    RECOVERY_CONFIRM = {"missing": "restore_original_identity", "relocated": "original_store_retired"}

    def recover_identity(self, *, store_id, confirm, profile_id=None):
        """Explicit operator recovery: re-bind THIS store to an identity its own
        records carry. ``missing``: the identity file was lost (e.g. a restore that
        skipped dotfiles). ``relocated``: this copy becomes the store; the operator
        confirms the original is retired (two live copies would release each
        other's holds). Never touches a hold; never adopts an id without evidence.
        A lost identity is ambiguous when the records carry several ids (a partial
        restore/merge): refused, so this store can never take over another live
        store's id. ``profile_id``: the caller's own Inbox store; it must be the
        store of a record carrying ``store_id`` (an unrelated profile is refused)."""
        core = self.core
        if not isinstance(store_id, str) or not STORE_ID_RE.match(store_id):
            raise _err(core, 400, "invalid_store_id")
        with core.locked():
            state, data = self._read_identity()
            if state == "ok":
                raise _err(core, 409, "notes_store_identity_present", {"store_id": data["store_id"]})
            if state == "corrupt":
                raise _err(core, 503, "notes_store_identity_corrupt",
                           {"action": "restore_identity_file_from_backup"})
            if confirm != self.RECOVERY_CONFIRM[state]:
                raise _err(core, 400, "recovery_confirmation_required", {"confirm": self.RECOVERY_CONFIRM[state]})
            ids, _proven = self.recorded_store_ids()
            if store_id not in ids or (state == "relocated" and data["store_id"] != store_id):
                raise _err(core, 409, "recovery_evidence_missing", {"store_ids": sorted(ids)})
            refs = self.all()
            if state == "missing" and len(ids) > 1:
                counts = {sid: sum(1 for r in refs if r.get("store_id") == sid) for sid in sorted(ids)}
                raise _err(core, 409, "recovery_evidence_ambiguous",
                           {"store_ids": sorted(ids), "ref_counts": counts,
                            "action": "move_other_store_records_aside_or_restore_identity_file"})
            if profile_id is None or not any(r.get("store_id") == store_id
                                             and (r.get("ref") or {}).get("inbox_profile_id") == profile_id
                       for r in refs):
                raise _err(core, 403, "identity_recovery_requires_store_owner")
            record = {"store_id": store_id, "path": self._current_path(), "created_at": core.now(),
                      "recovered_from": state, "recovered_at": core.now()}
            if state == "relocated":
                record.update(created_at=data.get("created_at"), previous_path=data["path"])
            core.atomic_write(self.dir() / IDENTITY_FILE, record)
            return {"store_id": store_id, "recovered": state,
                    "refs_with_store_id": sum(1 for r in refs if r.get("store_id") == store_id),
                    "refs_other_store": sum(1 for r in refs if r.get("store_id") not in (None, store_id))}

    def holder(self):
        return HOLDER_PREFIX + self.identity()

    @staticmethod
    def _foreign(ref, holder):
        """A record from ANOTHER store (partial restore / merge): never held,
        released or purged under this store's holder."""
        sid = ref.get("store_id")
        return sid is not None and HOLDER_PREFIX + str(sid) != holder

    # ------------------------------------------------------ write authority --
    def _routed(self, port):
        routed = getattr(port, "routed", None)
        if not isinstance(routed, bool):
            # An Inbox bridge without the write-authority contract: fail closed.
            raise _err(self.core, 503, "counterpart_incompatible")
        return routed

    def _placed_by(self, port, ref):
        """Who placed this membership: the record, else the Inbox hold (written by
        the Inbox at keep time). Never the current caller's claim."""
        placed = ref.get("placed_by_profile")
        if placed:
            return placed
        item_id = (ref.get("ref") or {}).get("item_id")
        try:
            for name in (self.holder(), LEGACY_HOLDER):
                for hold in port.holds(name, item_id=item_id):
                    if hold.get("hold_id") == ref["id"]:
                        return hold.get("placed_by_profile")
        except self.core.NotesError:
            raise
        except Exception as exc:  # noqa: BLE001 - attribution unknown: deny, typed (never the caller's word)
            if not isinstance(getattr(exc, "code", None), str):
                raise  # a genuine bug surfaces as itself, never as a typed state
            raise _err(self.core, 503, "membership_attribution_unavailable") from None
        return None

    def _authorize(self, port, ref):
        """Write authority for one membership (see module docstring)."""
        core = self.core
        if not self._owned_by(port, ref):
            raise _err(core, 403, "inbox_admission_required")
        if not self._routed(port):
            return
        placed = self._placed_by(port, ref)
        if placed is None or placed != getattr(port, "caller_profile", None):
            raise _err(core, 403, "membership_write_denied",
                       {"placed_by_profile": placed, "action": "ask_store_owner"})

    def _may_write(self, port, ref):
        try:
            self._authorize(port, ref)
        except Exception:  # noqa: BLE001 - bulk paths (folder delete, trash-empty) fail closed: no write, no abort
            return False
        return True

    # ------------------------------------------------------------- public --
    @staticmethod
    def public(ref):
        annotation = ref.get("annotation") or {}
        return {
            "id": ref["id"], "kind": "inbox_report", "folder_id": ref.get("folder_id"),
            "ref": dict(ref.get("ref") or {}),
            "pinned": bool(ref.get("pinned")),
            "created_at": ref.get("created_at"), "updated_at": ref.get("updated_at"),
            "deleted_at": ref.get("deleted_at"), "rev": ref.get("rev", 1),
            "phase": ref.get("phase"),
            # Never hidden: a membership whose hold release is still pending shows here.
            "pending": "release_hold" if ref.get("phase") == "releasing" else None,
            "annotation": {"text": annotation.get("text", ""), "rev": annotation.get("rev", 0),
                           "updated_at": annotation.get("updated_at")},
            # Attribution only (null for records older than REFS_API 2 attribution).
            "placed_by_profile": ref.get("placed_by_profile"),
        }

    def list(self):
        """Every membership, including Recently Deleted and pending releases."""
        with self.core.locked():
            refs = self.all()
        refs.sort(key=lambda r: (r.get("created_at") or 0, r["id"]))
        return [self.public(r) for r in refs]

    # --------------------------------------------------------------- keep --
    def keep(self, port, *, item_id, content_digest, folder_id=None, client_mutation_id=None):
        """Keep a report. An existing/replayed membership is returned as-is: keeping
        what another profile kept never transfers its attribution (write authority)."""
        core = self.core
        if not isinstance(item_id, str) or not ITEM_RE.match(item_id):
            raise _err(core, 400, "invalid_item_id")
        if not isinstance(content_digest, str) or not DIGEST_RE.match(content_digest):
            raise _err(core, 400, "invalid_content_digest")
        if not isinstance(client_mutation_id, str) or not MUTATION_RE.match(client_mutation_id):
            raise _err(core, 400, "client_mutation_id_required")
        profile_id = port.profile_id
        with core.locked():
            holder = self.holder()  # identity first: never write an intent we cannot hold safely
            fid = str(folder_id or core.DEFAULT_FOLDER_ID)
            if fid not in core.folder_ids():
                raise _err(core, 400, "unknown_folder")
            triple = {"inbox_profile_id": profile_id, "item_id": item_id, "content_digest": content_digest}
            request = hashlib.sha256(json.dumps([triple, fid], sort_keys=True).encode()).hexdigest()
            refs = self.all()
            for ref in refs:
                if ref.get("client_mutation_id") == client_mutation_id:
                    if ref.get("request_digest") != request:
                        raise _err(core, 409, "mutation_key_conflict")
                    if self._foreign(ref, holder):
                        raise _err(core, 409, "reference_store_mismatch", self.public(ref))
                    if ref.get("phase") == "pending_hold":
                        return self._activate(port, ref, holder), "replayed"
                    if ref.get("phase") == "releasing":
                        raise _err(core, 410, "reference_released")
                    return self.public(ref), "replayed"
            for ref in refs:
                if (ref.get("ref") == triple and ref.get("folder_id") == fid and not ref.get("deleted_at")
                        and ref.get("phase") in ("active", "pending_hold") and not self._foreign(ref, holder)):
                    if ref.get("phase") == "pending_hold":
                        return self._activate(port, ref, holder), "existing"
                    return self.public(ref), "existing"
            item = self._port(port.detail, item_id)
            if item.get("content_digest") != content_digest:
                raise _err(core, 409, "content_digest_mismatch", {"content_digest": item.get("content_digest")})
            ts = core.now()
            ref = {"id": "r" + uuid.uuid4().hex, "v": REFS_API, "folder_id": fid, "ref": triple,
                   "pinned": False, "created_at": ts, "updated_at": ts, "deleted_at": None, "rev": 1,
                   "annotation": {"text": "", "rev": 0, "updated_at": None},
                   "phase": "pending_hold", "client_mutation_id": client_mutation_id,
                   "request_digest": request, "store_id": holder[len(HOLDER_PREFIX):],
                   "placed_by_profile": getattr(port, "caller_profile", None)}
            self.save(ref)  # durable intent BEFORE the Inbox side effect
            return self._activate(port, ref, holder), "created"

    def _activate(self, port, ref, holder):
        core = self.core
        if getattr(port, "routed", None) is True and not ref.get("placed_by_profile"):
            # The hold would be attributed to this routed reader: only the store owner finishes it.
            raise _err(core, 403, "membership_write_denied", {"placed_by_profile": None, "action": "ask_store_owner"})
        r = ref["ref"]
        try:
            port.place_hold(r["item_id"], r["content_digest"], ref["id"], holder)
        except Exception as exc:  # noqa: BLE001 - classified below, never swallowed
            status = getattr(exc, "status", 503)
            if status in DEFINITIVE:
                # The membership never became visible as kept: drop the intent.
                self._path(ref["id"]).unlink(missing_ok=True)
            raise _err(core, status if status in DEFINITIVE else 503,
                       getattr(exc, "code", "inbox_unavailable") if status in DEFINITIVE else "keep_pending_retry")
        ref["phase"] = "active"
        ref.setdefault("store_id", holder[len(HOLDER_PREFIX):])
        self.save(ref)
        return self.public(ref)

    def _port(self, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 - translated, never swallowed
            raise _err(self.core, getattr(exc, "status", 503), getattr(exc, "code", "inbox_unavailable"),
                       getattr(exc, "current", None)) from None

    # ---------------------------------------------------- membership edits --
    # Every edit takes the admitted ``port`` and checks write authority under the
    # same lock as the write (see module docstring).
    def get(self, ref_id):
        with self.core.locked():
            return self.public(self._require(ref_id))

    def raw(self, ref_id):
        with self.core.locked():
            return self._require(ref_id)

    def update(self, ref_id, payload, *, port):
        core = self.core
        with core.locked():
            ref = self._require(ref_id, mutable=True)
            self._authorize(port, ref)
            base = payload.get("base_rev")
            if base is None:
                raise _err(core, 428, "base_rev_required")
            if base != ref.get("rev"):
                raise _err(core, 409, "stale_revision", self.public(ref))
            if "folder_id" in payload:
                fid = str(payload["folder_id"])
                if fid not in core.folder_ids():
                    raise _err(core, 400, "unknown_folder")
                ref["folder_id"] = fid
            if "pinned" in payload:
                ref["pinned"] = bool(payload["pinned"])
            ref["rev"] = int(ref.get("rev", 1)) + 1
            ref["updated_at"] = core.now()
            self.save(ref)
            return self.public(ref)

    def annotate(self, ref_id, *, text, base_rev, port):
        """Annotation has its own revision; membership edits never conflict with it."""
        core = self.core
        if not isinstance(text, str) or len(text) > MAX_ANNOTATION_CHARS or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
            raise _err(core, 400, "invalid_annotation")
        if type(base_rev) is not int:
            raise _err(core, 428, "annotation_base_rev_required")
        with core.locked():
            ref = self._require(ref_id, mutable=True)
            self._authorize(port, ref)
            current = ref.get("annotation") or {"text": "", "rev": 0}
            if base_rev != current.get("rev", 0):
                raise _err(core, 409, "stale_annotation", self.public(ref)["annotation"])
            ref["annotation"] = {"text": text, "rev": int(current.get("rev", 0)) + 1, "updated_at": core.now()}
            if ref.get("deleted_at"):
                # In Recently Deleted the membership rev fences purge: a purge holding the
                # rev from before this edit gets 409 stale_revision, never loses the text.
                ref["rev"] = int(ref.get("rev", 1)) + 1
            self.save(ref)
            return self.public(ref)

    def trash(self, ref_id, base_rev=None, *, port):
        core = self.core
        with core.locked():
            ref = self._require(ref_id, mutable=True)
            self._authorize(port, ref)
            if base_rev is not None and base_rev != ref.get("rev"):
                raise _err(core, 409, "stale_revision", self.public(ref))
            if ref.get("deleted_at"):
                return self.public(ref), False
            ref["deleted_at"] = core.now()
            ref["pinned"] = False
            ref["rev"] = int(ref.get("rev", 1)) + 1
            self.save(ref)
            return self.public(ref), True

    def restore(self, ref_id, *, port):
        """Serialized with purge by the store lock: once this returns, no purge
        holding an older revision can remove the membership (or its annotation)."""
        core = self.core
        with core.locked():
            ref = self._require(ref_id, mutable=True)
            self._authorize(port, ref)
            ref["deleted_at"] = None
            if ref.get("folder_id") not in core.folder_ids():
                ref["folder_id"] = core.DEFAULT_FOLDER_ID
            ref["rev"] = int(ref.get("rev", 1)) + 1
            self.save(ref)
            return self.public(ref)

    def trash_in_folders(self, folder_ids, ports):
        """Folder deletion (a Notes operation). ``ports`` maps an Inbox profile id to
        the request's admitted port (absent: not admitted). A membership the caller
        may write moves to Recently Deleted (reversible; hold kept). Any other
        membership only moves to the built-in default folder: never trashed, so a
        later expiry can never complete a deletion the caller had no right to.
        Returns (trashed, moved)."""
        core = self.core
        trashed = moved = 0
        with core.locked():
            for ref in self.all():
                if ref.get("folder_id") not in folder_ids or ref.get("phase") == "releasing":
                    continue
                ref["folder_id"] = core.DEFAULT_FOLDER_ID
                port = ports.get((ref.get("ref") or {}).get("inbox_profile_id"))
                if port is not None and self._may_write(port, ref):
                    if not ref.get("deleted_at"):
                        ref["deleted_at"] = core.now()
                        trashed += 1
                    ref["pinned"] = False
                else:
                    moved += 1
                ref["rev"] = int(ref.get("rev", 1)) + 1
                self.save(ref)
        return trashed, moved

    # ---------------------------------------------------- permanent removal --
    def _owned_by(self, port, ref):
        return port is not None and port.profile_id == (ref.get("ref") or {}).get("inbox_profile_id")

    def purge(self, ref_id, port, *, base_rev):
        """Permanent removal of a TRASHED membership by a client (admitted port with
        write authority). State and ``base_rev`` are re-checked under the store lock
        that also covers the release, so a restore/keep acknowledged earlier always
        wins (409) and a stale client can never purge. Releases only this
        reference's hold; deletes the file only after the Inbox confirms, otherwise
        the ref stays VISIBLE as phase=releasing / pending=release_hold and a retry
        needs the same ``base_rev``."""
        core = self.core
        with core.locked():
            ref = self.load(ref_id)
            if ref is None:
                raise _err(core, 404, "reference_not_found")
            self._authorize(port, ref)
            if ref.get("phase") != "releasing" and not ref.get("deleted_at"):
                raise _err(core, 409, "reference_not_trashed", self.public(ref))
            if base_rev is None:
                raise _err(core, 428, "base_rev_required")
            if type(base_rev) is not int:
                raise _err(core, 400, "invalid_base_rev")
            if base_rev != ref.get("rev"):
                raise _err(core, 409, "stale_revision", self.public(ref))
            holder = self.holder()
            if self._foreign(ref, holder):
                raise _err(core, 409, "reference_store_mismatch", self.public(ref))
            if ref.get("phase") != "releasing":
                ref["phase"] = "releasing"
                self.save(ref)
            return self._release(port, ref, holder)

    def _release(self, port, ref, holder):
        pending = {"id": ref["id"], "permanent": True, "hold_released": False, "pending": "release_hold",
                   "rev": ref.get("rev")}
        if not self._owned_by(port, ref) or self._foreign(ref, holder):
            return pending
        try:
            port.release_hold(ref["id"], holder)
        except Exception:  # noqa: BLE001 - fail-safe: keep the hold and the (visible) releasing record
            return pending
        self._path(ref["id"]).unlink(missing_ok=True)
        return {"id": ref["id"], "permanent": True, "hold_released": True}

    def complete_pending_releases(self, port, *, item_id=None):
        """Finish releases left pending for THIS admitted port (optionally one item).
        Internal: these memberships were already authorized and fenced when the
        purge began (phase=releasing cannot be restored or edited)."""
        done = 0
        with self.core.locked():
            holder = self.holder()
            for ref in self.all():
                r = ref.get("ref") or {}
                if (ref.get("phase") == "releasing" and self._owned_by(port, ref)
                        and (item_id is None or r.get("item_id") == item_id)):
                    if self._release(port, ref, holder)["hold_released"]:
                        done += 1
        return done

    def _expired(self, port, holder, retention_s=None):
        core = self.core
        cutoff = core.now() - (core.TRASH_RETENTION_S if retention_s is None else retention_s)
        return [r for r in self.all() if r.get("deleted_at") and r["deleted_at"] < cutoff
                and r.get("phase") != "releasing" and self._owned_by(port, r) and not self._foreign(r, holder)]

    def purge_expired(self, port, retention_s=None):
        """Trash retention for memberships (same 30 days as notes), admitted only.
        Internal: state is read fresh under the lock that covers the release."""
        out = []
        with self.core.locked():
            holder = self.holder()
            for ref in self._expired(port, holder, retention_s):
                ref["phase"] = "releasing"
                self.save(ref)
                out.append(self._release(port, ref, holder))
        return out

    def empty_trash_for(self, port):
        """Empty Recently Deleted for one admitted store: only memberships trashed
        at this moment (read under the lock) that the caller may write."""
        out = []
        with self.core.locked():
            holder = self.holder()
            for ref in self.all():
                if (ref.get("deleted_at") and ref.get("phase") != "releasing" and not self._foreign(ref, holder)
                        and self._may_write(port, ref)):
                    ref["phase"] = "releasing"
                    self.save(ref)
                    out.append(self._release(port, ref, holder))
        return out

    # ------------------------------------------------------------ recovery --
    def reconcile(self, port, *, orphan_grace_s=ORPHAN_HOLD_GRACE_S, now_ns=None):
        """Repair interrupted two-store operations for THIS port's Inbox and THIS store's holds only."""
        import time as _time
        core = self.core
        now_ns = _time.time_ns() if now_ns is None else now_ns
        if self._routed(port):
            # Expiry, orphan release and hold re-placement act on every membership of the
            # store (and attribute re-placed holds to the caller): store owner only.
            raise _err(core, 403, "reconcile_requires_store_owner")
        with core.locked():
            holder = self.holder()
            store_id = holder[len(HOLDER_PREFIX):]
            summary = {"inbox_profile_id": port.profile_id, "store_id": store_id,
                       "holder": holder, "activated": 0, "abandoned": 0, "released": 0, "expired": 0,
                       "orphan_holds_released": 0, "holds_restored": 0, "legacy_holds_adopted": 0,
                       "unresolved": [], "retained": 0}
            on_disk = self.ids_on_disk()
            # Records older than per-record store ids get this (verified) store's id,
            # so a later loss of the identity file stays recoverable.
            for ref in self.all():
                if ref.get("store_id") is None:
                    ref["store_id"] = store_id
                    self.save(ref)
            mine = {r["id"] for r in self.all() if self._owned_by(port, r) and not self._foreign(r, holder)}
            # Pre-REFS_API-2 holds of THIS store's own refs move to its scoped holder.
            for hold in port.holds(LEGACY_HOLDER):
                if hold["hold_id"] in mine and port.adopt_legacy_hold(hold["hold_id"], holder).get("adopted"):
                    summary["legacy_holds_adopted"] += 1
            for ref in self._expired(port, holder):
                ref["phase"] = "releasing"
                self.save(ref)
                summary["expired"] += 1
            for ref in self.all():
                if not self._owned_by(port, ref):
                    continue
                phase = ref.get("phase")
                if self._foreign(ref, holder):
                    # Another store's record: never re-held or released here (no blind adoption).
                    summary["unresolved"].append({"id": ref["id"], "phase": phase, "code": "reference_store_mismatch"})
                    continue
                if phase == "pending_hold":
                    try:
                        self._activate(port, ref, holder)
                        summary["activated"] += 1
                    except core.NotesError as exc:
                        if exc.status in DEFINITIVE:
                            summary["abandoned"] += 1
                        else:
                            summary["unresolved"].append({"id": ref["id"], "phase": phase})
                elif phase == "releasing":
                    result = self._release(port, ref, holder)
                    if result["hold_released"]:
                        summary["released"] += 1
                    else:
                        summary["unresolved"].append({"id": ref["id"], "phase": phase})
                elif phase == "active":
                    r = ref["ref"]
                    try:
                        placed = port.place_hold(r["item_id"], r["content_digest"], ref["id"], holder)
                        if placed.get("status") == "created":
                            summary["holds_restored"] += 1
                    except Exception as exc:  # noqa: BLE001 - never delete a ref on resolver failure
                        # Includes item_deleted: a dangling ref (e.g. after an unfenced
                        # downgrade) is reported, never counted healthy.
                        summary["unresolved"].append({"id": ref["id"], "phase": phase,
                                                      "code": getattr(exc, "code", "inbox_unavailable")})
            # Orphan holds: OWN holder only; listing must succeed definitively first.
            for hold in port.holds(holder):
                if hold["hold_id"] in on_disk:
                    continue
                if now_ns - int(hold.get("created_at") or now_ns) < orphan_grace_s * 1_000_000_000:
                    summary["retained"] += 1
                    continue
                port.release_hold(hold["hold_id"], holder)
                summary["orphan_holds_released"] += 1
        return summary

    # -------------------------------------------------------------- search --
    def search(self, query, report_ids=None, profile_id=None, folder_id=None):
        """Typed matches over live (not trashed) references.

        ``report_ids`` are item ids an ADMITTED Inbox scope matched for the query
        (with its server-side filters); only refs pinned to that scope's
        ``profile_id`` can match on report text.
        """
        needle = (query or "").strip().lower()
        if not needle:
            return []
        report_ids = set(report_ids or ())
        out = []
        with self.core.locked():
            for ref in self.all():
                if ref.get("deleted_at") or ref.get("phase") != "active":
                    continue
                r = ref.get("ref") or {}
                if profile_id is not None and r.get("inbox_profile_id") != profile_id:
                    continue  # only memberships of the ONE admitted store being searched
                if folder_id is not None and ref.get("folder_id") != folder_id:
                    continue
                matched = []
                if r.get("inbox_profile_id") == profile_id and r.get("item_id") in report_ids:
                    matched.append("report")
                if needle in str((ref.get("annotation") or {}).get("text", "")).lower():
                    matched.append("annotation")
                if matched:
                    out.append({"type": "report_ref", "id": ref["id"], "ref": dict(r), "matched": matched})
        return out


def ref_store(core: Any) -> RefStore:
    return RefStore(core)
