"""RefStore unit tests with a fake Inbox port (no Hermes core, no Inbox).

The real cross-store behaviour is covered by tests_integration/ (real routes,
real Inbox store); these pin the Notes-side protocol rules in the baseline env.
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class PortError(Exception):
    def __init__(self, code, status):
        super().__init__(code)
        self.code, self.status, self.current = code, status, None


class FakePort:
    profile_id = "a" * 32
    routed = False  # the store owner (fix round 2 write-authority contract)
    caller_profile = "default"

    def __init__(self):
        self.items = {"item1": {"id": "item1", "content_digest": "d" * 64, "title": "Weekly"}}
        self.held = {}
        self.fail = None

    def detail(self, item_id):
        if item_id not in self.items:
            raise PortError("not_found", 404)
        return self.items[item_id]

    def place_hold(self, item_id, digest, hold_id, holder):
        if self.fail:
            raise self.fail
        status = "existing" if (holder, hold_id) in self.held else "created"
        self.held[(holder, hold_id)] = {"hold_id": hold_id, "holder": holder, "item_id": item_id, "created_at": 0}
        return {"status": status}

    def release_hold(self, hold_id, holder):
        if self.fail:
            raise self.fail
        return {"released": self.held.pop((holder, hold_id), None) is not None}

    def holds(self, holder, *, item_id=None):
        return [h for h in self.held.values() if h["holder"] == holder
                and (item_id is None or h["item_id"] == item_id)]

    def adopt_legacy_hold(self, hold_id, holder):
        legacy = self.held.pop(("hermes-notes", hold_id), None)
        if legacy is not None:
            self.held[(holder, hold_id)] = dict(legacy, holder=holder)
        return {"adopted": legacy is not None}

    def held_ids(self):
        return [hold_id for _holder, hold_id in self.held]


class RefStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HERMES_NOTES_DIR"] = self.tmp.name
        self.core = _load("hn_core_refs_unit", "notes_core.py")
        self.refs = _load("hn_refs_unit", "notes_refs.py").RefStore(self.core)
        self.port = FakePort()

    def tearDown(self):
        os.environ.pop("HERMES_NOTES_DIR", None)
        self.tmp.cleanup()

    def keep(self, mutation="m1"):
        return self.refs.keep(self.port, item_id="item1", content_digest="d" * 64, client_mutation_id=mutation)

    def test_transient_hold_failure_leaves_pending_then_replay_activates(self):
        self.port.fail = PortError("storage_unavailable", 503)
        with self.assertRaises(self.core.NotesError) as ctx:
            self.keep()
        self.assertEqual(ctx.exception.detail["code"], "keep_pending_retry")
        self.assertEqual([r["phase"] for r in self.refs.list()], ["pending_hold"])
        self.port.fail = None
        ref, status = self.keep()
        self.assertEqual((status, ref["phase"]), ("replayed", "active"))
        self.assertEqual(self.port.held_ids(), [ref["id"]])
        holder = next(iter(self.port.held))[0]
        self.assertRegex(holder, r"^hermes-notes-[a-f0-9]{32}$")  # store-scoped holder

    def test_definitive_failure_drops_intent(self):
        self.port.fail = PortError("item_deleted", 410)
        with self.assertRaises(self.core.NotesError) as ctx:
            self.keep()
        self.assertEqual(ctx.exception.status, 410)
        self.assertEqual(self.refs.list(), [])

    def test_annotation_and_membership_versions_are_independent(self):
        ref, _ = self.keep()
        a = self.refs.annotate(ref["id"], text="note", base_rev=0, port=self.port)
        self.assertEqual((a["annotation"]["rev"], a["rev"]), (1, ref["rev"]))
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.annotate(ref["id"], text="stale", base_rev=0, port=self.port)
        self.assertEqual(ctx.exception.status, 409)
        moved = self.refs.update(ref["id"], {"base_rev": ref["rev"], "pinned": True}, port=self.port)
        self.assertEqual(moved["annotation"]["text"], "note")
        with self.assertRaises(self.core.NotesError):
            self.refs.annotate(ref["id"], text="bad\x00", base_rev=1, port=self.port)

    def test_purge_without_admission_is_refused_and_failed_release_stays_visible(self):
        ref, _ = self.keep()
        trashed, _ = self.refs.trash(ref["id"], port=self.port)
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.purge(ref["id"], None, base_rev=trashed["rev"])  # no admitted Inbox port: typed refusal
        self.assertEqual(ctx.exception.detail["code"], "inbox_admission_required")
        self.assertEqual(self.refs.get(ref["id"])["phase"], "active")
        self.port.fail = PortError("storage_unavailable", 503)
        result = self.refs.purge(ref["id"], self.port, base_rev=trashed["rev"])
        self.assertEqual(result["hold_released"], False)
        listed = self.refs.list()  # never hidden: Recently Deleted shows the pending release
        self.assertEqual([(r["id"], r["phase"], r["pending"]) for r in listed],
                         [(ref["id"], "releasing", "release_hold")])
        self.assertIn(ref["id"], self.port.held_ids())  # retention wins on uncertainty
        self.assertTrue((Path(self.tmp.name) / "refs" / f"{ref['id']}.json").exists())
        self.port.fail = None
        self.assertEqual(self.refs.complete_pending_releases(self.port), 1)
        self.assertEqual(self.refs.list(), [])

    def test_store_identity_is_persisted_and_fails_safe(self):
        first = self.refs.identity()
        self.assertEqual(self.refs.identity(), first)
        identity = Path(self.tmp.name) / "refs" / ".store-id.json"
        identity.write_text("{broken")
        with self.assertRaises(self.core.NotesError) as ctx:
            self.keep("m9")
        self.assertEqual(ctx.exception.detail["code"], "notes_store_identity_corrupt")
        self.assertEqual(self.refs.list(), [])  # no intent written without a safe holder

    def test_purge_rechecks_trashed_state_and_base_rev_under_the_lock(self):
        ref, _ = self.keep()
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.purge(ref["id"], self.port, base_rev=ref["rev"])
        self.assertEqual((ctx.exception.status, ctx.exception.detail["code"]), (409, "reference_not_trashed"))
        trashed, _ = self.refs.trash(ref["id"], port=self.port)
        for base_rev, expected in ((None, (428, "base_rev_required")), (trashed["rev"] - 1, (409, "stale_revision")),
                                   ("1", (400, "invalid_base_rev"))):
            with self.assertRaises(self.core.NotesError) as ctx:
                self.refs.purge(ref["id"], self.port, base_rev=base_rev)
            self.assertEqual((ctx.exception.status, ctx.exception.detail["code"]), expected)
        self.assertEqual(self.port.held_ids(), [ref["id"]])  # nothing released
        restored = self.refs.restore(ref["id"], port=self.port)
        with self.assertRaises(self.core.NotesError):
            self.refs.purge(ref["id"], self.port, base_rev=trashed["rev"])  # the acknowledged restore wins
        self.assertEqual(self.refs.get(ref["id"])["rev"], restored["rev"])

    def test_lost_identity_with_records_fails_closed_and_recovers_only_with_evidence(self):
        ref, _ = self.keep()
        store_id = self.refs.identity()
        identity = Path(self.tmp.name) / "refs" / ".store-id.json"
        identity.unlink()
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.holder()
        self.assertEqual(ctx.exception.detail["code"], "notes_store_identity_missing")
        self.assertEqual(ctx.exception.detail["current"]["store_ids"], [store_id])
        self.assertFalse(identity.exists())
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.recover_identity(store_id="f" * 32, confirm="restore_original_identity")
        self.assertEqual(ctx.exception.detail["code"], "recovery_evidence_missing")
        with self.assertRaises(self.core.NotesError) as ctx:  # G7: only the records' own Inbox store
            self.refs.recover_identity(store_id=store_id, confirm="restore_original_identity", profile_id="b" * 32)
        self.assertEqual(ctx.exception.detail["code"], "identity_recovery_requires_store_owner")
        out = self.refs.recover_identity(store_id=store_id, confirm="restore_original_identity",
                                         profile_id=self.port.profile_id)
        self.assertEqual((out["store_id"], out["recovered"], out["refs_with_store_id"]), (store_id, "missing", 1))
        self.assertEqual(self.refs.identity(), store_id)
        self.assertEqual(self.port.held_ids(), [ref["id"]])

    def test_a7_recover_identity_without_profile_id_fails_closed(self):
        ref, _ = self.keep()
        store_id = self.refs.identity()
        record = Path(self.tmp.name) / "refs" / f"{ref['id']}.json"
        data = self.refs.raw(ref["id"])
        data.pop("ref")  # a record with no `ref` must never stand in for the caller's store
        self.core.atomic_write(record, data)
        (Path(self.tmp.name) / "refs" / ".store-id.json").unlink()
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.recover_identity(store_id=store_id, confirm="restore_original_identity")
        self.assertEqual((ctx.exception.status, ctx.exception.detail["code"]),
                         (403, "identity_recovery_requires_store_owner"))
        self.assertFalse((Path(self.tmp.name) / "refs" / ".store-id.json").exists())

    def test_routed_port_writes_only_memberships_it_placed(self):
        ref, _ = self.keep()  # placed by the owner ("default")

        class Grantee(FakePort):
            routed, caller_profile = True, "worker"
        grantee = Grantee()
        grantee.held = self.port.held
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.annotate(ref["id"], text="x", base_rev=0, port=grantee)
        self.assertEqual((ctx.exception.status, ctx.exception.detail["code"]), (403, "membership_write_denied"))
        own, _ = self.refs.keep(grantee, item_id="item1", content_digest="d" * 64, client_mutation_id="g1",
                                folder_id=self.core.create_folder("G")["id"])
        self.assertEqual(own["placed_by_profile"], "worker")
        self.assertEqual(self.refs.annotate(own["id"], text="ok", base_rev=0, port=grantee)["annotation"]["rev"], 1)

        class Skewed:  # an Inbox bridge without the write-authority contract
            profile_id = FakePort.profile_id
        with self.assertRaises(self.core.NotesError) as ctx:
            self.refs.restore(ref["id"], port=Skewed())
        self.assertEqual(ctx.exception.detail["code"], "counterpart_incompatible")

    def test_search_ignores_trashed_and_untrusted_title(self):
        ref, _ = self.keep()
        self.refs.annotate(ref["id"], text="zebra plan", base_rev=0, port=self.port)
        self.assertEqual([h["matched"] for h in self.refs.search("zebra", (), self.port.profile_id)], [["annotation"]])
        self.assertEqual(self.refs.search("weekly", (), self.port.profile_id), [])  # title_hint not searched
        self.assertEqual(self.refs.search("x", {"item1"}, self.port.profile_id)[0]["matched"], ["report"])
        self.assertEqual(self.refs.search("x", {"item1"}, "b" * 32), [])  # other inbox's matches never apply
        self.refs.trash(ref["id"], port=self.port)
        self.assertEqual(self.refs.search("zebra", {"item1"}, self.port.profile_id), [])

    def test_refs_are_invisible_to_notes_and_sweeper(self):
        self.keep()
        self.assertEqual(self.core.all_notes(), [])
        self.assertEqual(self.core.sweep_orphan_attachments(force=True), 0)
        self.assertEqual(len(self.refs.list()), 1)


if __name__ == "__main__":
    unittest.main()
