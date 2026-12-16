"""Fix round F2 regressions for the Notes <-> Inbox bridge (re-review 1: N1-N6).

Real production routers of both plugins, real stores, real per-profile config,
real send path and pairing (see harness.py). Monkeypatches only INTERLEAVE a
real concurrent operation at a real route boundary or inject a failure; no
acceptance relies on mocks.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
from types import SimpleNamespace

import pytest

import harness
from harness import INBOX, INTENT, NOTES
from test_inbox_bridge import desktop_delete, inbox_detail, keep


def code(response):
    body = response.json()
    return body.get("code") or (body.get("detail") or {}).get("code")


def current(response):
    return (response.json().get("detail") or {}).get("current")


def grant(world, *profiles):
    world.settings["default"]["notebook_reader_profiles"] = list(profiles)


def age_holds(world):
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("UPDATE holds SET created_at=1")
    db.commit()
    db.close()


def holds(world):
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    try:
        return sorted(db.execute("SELECT holder, hold_id, placed_by_profile FROM holds").fetchall())
    finally:
        db.close()


def held(client, item):
    return inbox_detail(client, item["item_id"]).json()["retention"]["held"]


def trashed(client, ref, profile="default"):
    """Move to Recently Deleted; returns the trashed membership (its rev fences the purge)."""
    out = client.delete(NOTES + f"/report-refs/{ref['id']}?profile={profile}&base_rev={ref['rev']}")
    assert out.status_code == 200 and out.json()["permanent"] is False, out.text
    return out.json()["ref"]


def identity_file(world):
    return world.notes_dir / "refs" / ".store-id.json"


# ============================================================== N1 purge ==

def test_n1_every_client_purge_route_requires_base_rev(env):
    world, client, _notes, package = env
    grant(world, "worker")
    item = harness.send_report(world, package)
    ref = trashed(client, keep(client, item).json()["ref"])
    iid, rid = item["item_id"], ref["id"]
    worker_item = harness.send_report(world, package, subject="W", body="w", attachment=None)
    wref = keep(client, worker_item, profile="worker", mutation="w1").json()["ref"]
    wref = trashed(client, wref, profile="worker")
    attempts = {
        "notes": client.delete(NOTES + f"/report-refs/{rid}"),
        "inbox_desktop": client.post(INBOX + f"/desktop/items/{iid}/notebook/{rid}/purge", json={"intent": "state"}),
        "inbox_phone": client.post(INBOX + f"/items/{iid}/notebook/{rid}/purge", headers=INTENT, json={}),
        "owner_desktop": client.post(INBOX + f"/owner/desktop/items/{worker_item['item_id']}/notebook/{wref['id']}"
                                     "/purge?profile=worker", json={"intent": "state"}),
        "owner_phone": client.post(INBOX + f"/owner/items/{worker_item['item_id']}/notebook/{wref['id']}"
                                   "/purge?profile=worker", headers=INTENT, json={}),
    }
    assert {k: (r.status_code, code(r)) for k, r in attempts.items()} == {
        k: (428, "base_rev_required") for k in attempts}
    assert held(client, item) and held(client, worker_item)  # nothing released
    # With the exact revision every route purges.
    ok = client.post(INBOX + f"/desktop/items/{iid}/notebook/{rid}/purge",
                     json={"intent": "state", "base_rev": ref["rev"]})
    assert ok.status_code == 200 and ok.json()["hold_released"] is True
    ok2 = client.post(INBOX + f"/owner/items/{worker_item['item_id']}/notebook/{wref['id']}/purge?profile=worker",
                      headers=INTENT, json={"base_rev": wref["rev"]})
    assert ok2.status_code == 200 and ok2.json()["hold_released"] is True


def test_n1_stale_revision_purge_is_denied_and_releases_nothing(env):
    """Probe test_rr_purge_ignores_stale_base_rev_defect flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = trashed(client, keep(client, item).json()["ref"])
    stale = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev'] - 1}")
    assert stale.status_code == 409 and code(stale) == "stale_revision" and current(stale)["rev"] == ref["rev"]
    inbox_stale = client.post(INBOX + f"/desktop/items/{item['item_id']}/notebook/{ref['id']}/purge",
                              json={"intent": "state", "base_rev": ref["rev"] + 1})
    assert inbox_stale.status_code == 409 and code(inbox_stale) == "stale_revision"
    assert held(client, item) and client.get(NOTES + f"/report-refs/{ref['id']}").status_code == 200
    # A purge on a membership that is not trashed is refused even with its current rev.
    other = keep(client, harness.send_report(world, package, subject="O", body="o"), mutation="k2").json()["ref"]
    live = client.delete(NOTES + f"/report-refs/{other['id']}?base_rev={other['rev']}")
    assert live.json()["permanent"] is False  # first delete trashes (existing rule)


def test_n1_restore_interleaved_before_notes_purge_wins(env, monkeypatch):
    """Probe test_rr_purge_after_concurrent_restore_destroys_restored_membership_defect
    flipped: a restore that commits between the route's read and the purge is kept."""
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": "my analysis"})
    ref = trashed(client, ref)
    real = notes_api._admitted_ref
    fired = []

    def interleaved(request, ref_id):
        result = real(request, ref_id)          # route has read current (trashed)
        if not fired:
            fired.append(1)
            notes_api.refs.restore(ref_id, port=result[1])  # concurrent, acknowledged restore
        return result
    with monkeypatch.context() as m:
        m.setattr(notes_api, "_admitted_ref", interleaved)
        purge = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev']}")
    assert fired and purge.status_code == 409 and code(purge) == "reference_not_trashed"
    after = client.get(NOTES + f"/report-refs/{ref['id']}").json()
    assert after["deleted_at"] is None and after["annotation"]["text"] == "my analysis"
    assert held(client, item)


def test_n1_restore_and_retrash_interleaved_is_fenced_by_revision(env, monkeypatch):
    """ABA: restored and re-trashed in between -> trashed again, but the rev moved on."""
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = trashed(client, keep(client, item).json()["ref"])
    real = notes_api._admitted_ref

    def interleaved(request, ref_id):
        result = real(request, ref_id)
        if notes_api.refs.get(ref_id)["deleted_at"]:
            notes_api.refs.restore(ref_id, port=result[1])
            notes_api.refs.trash(ref_id, port=result[1])
        return result
    with monkeypatch.context() as m:
        m.setattr(notes_api, "_admitted_ref", interleaved)
        purge = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev']}")
    assert purge.status_code == 409 and code(purge) == "stale_revision"
    assert current(purge)["rev"] == ref["rev"] + 2 and held(client, item)


def test_n1_restore_interleaved_before_inbox_purge_wins(env, monkeypatch):
    """Probe test_rr_inbox_purge_after_concurrent_restore_defect flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    iid, rid = item["item_id"], ref["id"]
    removed = client.post(INBOX + f"/desktop/items/{iid}/notebook/{rid}/remove",
                          json={"intent": "state", "base_rev": ref["rev"]}).json()["ref"]
    api = harness.inbox_module(package, "api")
    real = api._own_ref
    fired = []

    def interleaved(refs, scope, item_id, ref_id):
        result = real(refs, scope, item_id, ref_id)
        if not fired:
            fired.append(1)
            refs.restore(ref_id, port=scope)
        return result
    with monkeypatch.context() as m:
        m.setattr(api, "_own_ref", interleaved)
        purge = client.post(INBOX + f"/desktop/items/{iid}/notebook/{rid}/purge",
                            json={"intent": "state", "base_rev": removed["rev"]})
    assert fired and purge.status_code == 409 and code(purge) in ("reference_not_trashed", "stale_revision")
    assert client.get(NOTES + f"/report-refs/{rid}").json()["deleted_at"] is None and held(client, item)


def test_n1_releasing_retry_requires_the_exact_revision(env, monkeypatch):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = trashed(client, keep(client, item).json()["ref"])
    bridge = harness.inbox_module(package, "bridge")
    with monkeypatch.context() as m:
        m.setattr(bridge.Scope, "release_hold", lambda self, *a, **k: (_ for _ in ()).throw(
            bridge.BridgeError("storage_unavailable", 503)))
        pending = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev']}").json()
    assert pending["hold_released"] is False and pending["pending"] == "release_hold"
    assert pending["rev"] == ref["rev"]  # the fence for the retry
    no_rev = client.delete(NOTES + f"/report-refs/{ref['id']}")
    wrong = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev'] - 1}")
    assert (no_rev.status_code, code(no_rev)) == (428, "base_rev_required")
    assert (wrong.status_code, code(wrong)) == (409, "stale_revision") and held(client, item)
    retry = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev']}")
    assert retry.status_code == 200 and retry.json()["hold_released"] is True and not held(client, item)


def test_n1_concurrency_soak_acknowledged_restore_or_keep_is_never_lost(env):
    """Plain threads, no monkeypatching: purge x2 (correct rev), restore and keep race."""
    world, client, _notes, package = env
    outcomes = []
    for trial in range(10):
        item = harness.send_report(world, package, subject=f"T{trial}", body=f"t{trial}", attachment=None)
        ref = keep(client, item, mutation=f"k{trial}").json()["ref"]
        client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": f"note {trial}"})
        ref = trashed(client, ref)
        barrier = threading.Barrier(4)

        def op(kind):
            barrier.wait()
            if kind == "purge":
                r = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={ref['rev']}")
                return kind, r.status_code, r.json()
            if kind == "restore":
                r = client.post(NOTES + f"/report-refs/{ref['id']}/restore")
                return kind, r.status_code, r.json()
            r = keep(client, item, mutation=f"k2-{trial}")
            return kind, r.status_code, r.json()
        with ThreadPoolExecutor(4) as pool:
            res = list(pool.map(op, ["purge", "purge", "restore", "keep"]))
        purged = [r for r in res if r[0] == "purge" and r[1] == 200 and r[2].get("permanent")]
        restore = next(r for r in res if r[0] == "restore")
        kept = next(r for r in res if r[0] == "keep")
        after = client.get(NOTES + f"/report-refs/{ref['id']}")
        outcomes.append(([(k, s) for k, s, _ in res], after.status_code))
        assert len(purged) + (restore[1] == 200) == 1, res  # exactly one of them wins
        if restore[1] == 200:  # acknowledged restore: membership AND annotation survive
            assert after.status_code == 200 and after.json()["deleted_at"] is None
            assert after.json()["annotation"]["text"] == f"note {trial}"
        assert kept[1] == 200 and client.get(NOTES + f"/report-refs/{kept[2]['ref']['id']}").status_code == 200
        assert held(client, item)  # the kept membership always pins the report
    print("N1 soak", outcomes)


# ======================================================= N2 store identity ==

def test_n2_new_refs_persist_their_store_id(env):
    world, client, _notes, package = env
    ref = keep(client, harness.send_report(world, package)).json()["ref"]
    store_id = json.loads(identity_file(world).read_text())["store_id"]
    record = json.loads((world.notes_dir / "refs" / f"{ref['id']}.json").read_text())
    assert record["store_id"] == store_id and record["placed_by_profile"] == "default"


def test_n2_missing_identity_with_existing_refs_fails_closed(env):
    """Probe test_rr_missing_store_identity_remints_and_strands_holds_defect flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    old_id = json.loads(identity_file(world).read_text())["store_id"]
    identity_file(world).unlink()
    age_holds(world)
    before = holds(world)
    rec = client.post(NOTES + "/report-refs/reconcile", json={})
    assert rec.status_code == 503 and code(rec) == "notes_store_identity_missing"
    assert current(rec) == {"store_ids": [old_id], "action": "restore_identity_file_or_recover_identity"}
    assert not identity_file(world).exists()  # nothing re-minted
    other = harness.send_report(world, package, subject="Other", body="other")
    assert code(keep(client, other, mutation="k2")) == "notes_store_identity_missing"
    t = trashed(client, ref)  # hold-neutral edits still work
    purge = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={t['rev']}")
    assert purge.status_code == 503 and code(purge) == "notes_store_identity_missing"
    assert client.get(NOTES + f"/report-refs/{ref['id']}/report").status_code == 200  # reads unaffected
    refused = desktop_delete(client, item["item_id"], inbox_detail(client, item["item_id"]).json()["state"]["revision"])
    assert refused.status_code == 409 and current(refused)["notes"]["code"] == "notes_store_identity_missing"
    assert holds(world) == before and [h[0] for h in before] == ["hermes-notes-" + old_id]


def test_n2_recover_identity_needs_ref_evidence_then_restores_full_function(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    old_id = json.loads(identity_file(world).read_text())["store_id"]
    identity_file(world).unlink()
    url = NOTES + "/report-refs/recover-identity"
    wrong = client.post(url, json={"store_id": "f" * 32, "confirm": "restore_original_identity"})
    assert wrong.status_code == 409 and code(wrong) == "recovery_evidence_missing"
    assert current(wrong)["store_ids"] == [old_id]
    unconfirmed = client.post(url, json={"store_id": old_id})
    assert unconfirmed.status_code == 400 and code(unconfirmed) == "recovery_confirmation_required"
    grant(world, "worker")
    routed = client.post(url + "?profile=worker", json={"store_id": old_id, "confirm": "restore_original_identity"})
    assert routed.status_code == 403 and code(routed) == "identity_recovery_requires_store_owner"
    ok = client.post(url, json={"store_id": old_id, "confirm": "restore_original_identity"})
    assert ok.status_code == 200 and ok.json()["store_id"] == old_id and ok.json()["recovered"] == "missing"
    again = client.post(url, json={"store_id": old_id, "confirm": "restore_original_identity"})
    assert again.status_code == 409 and code(again) == "notes_store_identity_present"
    age_holds(world)
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["store_id"] == old_id and summary["holds_restored"] == 0 and summary["orphan_holds_released"] == 0
    t = trashed(client, ref)
    assert client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={t['rev']}").json()["hold_released"] is True
    rev = inbox_detail(client, item["item_id"]).json()["state"]["revision"]
    assert desktop_delete(client, item["item_id"], rev).status_code == 200 and holds(world) == []


def test_n2_relocated_copy_rebinds_only_on_explicit_retirement(env, monkeypatch, tmp_path):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    old_id = json.loads(identity_file(world).read_text())["store_id"]
    copy = tmp_path / "relocated-store"
    shutil.copytree(world.notes_dir, copy)
    monkeypatch.setenv("HERMES_NOTES_DIR", str(copy))
    assert code(client.post(NOTES + "/report-refs/reconcile", json={})) == "notes_store_relocated"
    url = NOTES + "/report-refs/recover-identity"
    plain = client.post(url, json={"store_id": old_id, "confirm": "restore_original_identity"})
    assert plain.status_code == 400 and code(plain) == "recovery_confirmation_required"
    assert current(plain) == {"confirm": "original_store_retired"}
    ok = client.post(url, json={"store_id": old_id, "confirm": "original_store_retired"})
    assert ok.status_code == 200 and ok.json()["recovered"] == "relocated"
    assert json.loads((copy / "refs" / ".store-id.json").read_text())["path"] == str(copy.resolve())
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["store_id"] == old_id and summary["unresolved"] == []
    assert client.get(NOTES + f"/report-refs/{ref['id']}/report").status_code == 200 and held(client, item)


def test_n2_two_stores_stay_isolated_through_identity_loss_and_recovery(env, monkeypatch, tmp_path):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    a_ref = keep(client, item).json()["ref"]
    a_id = json.loads(identity_file(world).read_text())["store_id"]
    monkeypatch.setenv("HERMES_NOTES_DIR", str(tmp_path / "store-b"))
    b_ref = keep(client, item, mutation="b1").json()["ref"]
    b_identity = tmp_path / "store-b" / "refs" / ".store-id.json"
    b_id = json.loads(b_identity.read_text())["store_id"]
    b_identity.unlink()
    # B cannot claim A's identity: none of B's records carry it.
    steal = client.post(NOTES + "/report-refs/recover-identity",
                        json={"store_id": a_id, "confirm": "restore_original_identity"})
    assert steal.status_code == 409 and code(steal) == "recovery_evidence_missing"
    assert current(steal)["store_ids"] == [b_id]
    assert client.post(NOTES + "/report-refs/recover-identity",
                       json={"store_id": b_id, "confirm": "restore_original_identity"}).status_code == 200
    age_holds(world)
    assert client.post(NOTES + "/report-refs/reconcile", json={}).json()["orphan_holds_released"] == 0
    assert {h[0] for h in holds(world)} == {"hermes-notes-" + a_id, "hermes-notes-" + b_id}
    assert a_ref["id"] != b_ref["id"]


def test_n2_ref_with_another_store_id_is_quarantined(env, monkeypatch, tmp_path):
    """Partial restore / merge: a record from store A copied into store B is never
    re-held, released or purged by B (no blind adoption)."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    a_ref = keep(client, item).json()["ref"]
    b_dir = tmp_path / "store-b"
    monkeypatch.setenv("HERMES_NOTES_DIR", str(b_dir))
    client.post(NOTES + "/report-refs/reconcile", json={})  # B gets its own identity
    shutil.copy(world.notes_dir / "refs" / f"{a_ref['id']}.json", b_dir / "refs" / f"{a_ref['id']}.json")
    before = holds(world)
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert {"id": a_ref["id"], "phase": "active", "code": "reference_store_mismatch"} in summary["unresolved"]
    assert summary["holds_restored"] == 0 and holds(world) == before
    t = trashed(client, a_ref)
    purge = client.delete(NOTES + f"/report-refs/{a_ref['id']}?base_rev={t['rev']}")
    assert purge.status_code == 409 and code(purge) == "reference_store_mismatch" and holds(world) == before


def test_n2_legacy_store_without_identity_or_store_ids_still_bootstraps(env):
    """Pre-REFS_API-2 records (v1, no store_id) never had an identity: mint once."""
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    rid = "r" + "2" * 32
    pid = client.get(INBOX + "/capabilities").json()["profile_id"]
    notes_api.core.atomic_write(world.notes_dir / "refs" / f"{rid}.json", {
        "id": rid, "v": 1, "folder_id": "notes", "phase": "active", "rev": 1, "created_at": 1.0, "updated_at": 1.0,
        "deleted_at": None, "pinned": False, "annotation": {"text": "", "rev": 0, "updated_at": None},
        "ref": {"inbox_profile_id": pid, "item_id": item["item_id"], "content_digest": item["content_digest"]}})
    harness.owner_store(world, package).place_hold(item["item_id"], content_digest=item["content_digest"],
                                                   holder="hermes-notes", hold_id=rid)
    assert not identity_file(world).exists()
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["legacy_holds_adopted"] == 1 and identity_file(world).exists()
    record = json.loads((world.notes_dir / "refs" / f"{rid}.json").read_text())
    assert record["store_id"] == summary["store_id"]  # stamped: a later identity loss is recoverable


# ------------------------------------------------- N2 backup/restore drill --

def _backup_inbox(world, dest):
    """Consistent copy of the owner Inbox store (SQLite online backup + objects)."""
    root = world.default / "omnia-inbox"
    dest.mkdir(parents=True)
    src = sqlite3.connect(root / "inbox.db")
    out = sqlite3.connect(dest / "inbox.db")
    src.backup(out)
    out.close()
    src.close()
    shutil.copytree(root / "objects", dest / "objects")
    for name in os.listdir(root):
        if name not in ("inbox.db", "inbox.db-wal", "inbox.db-shm", "objects") and (root / name).is_file():
            shutil.copy2(root / name, dest / name)


def _restore_inbox(world, src):
    root = world.default / "omnia-inbox"
    shutil.rmtree(root)
    shutil.copytree(src, root)


def _attachment_ok(client, ref_id):
    report = client.get(NOTES + f"/report-refs/{ref_id}/report")
    if report.status_code != 200:
        return report.status_code, code(report)
    att = report.json()["report"]["attachments"][0]
    blob = client.get(NOTES + f"/report-refs/{ref_id}/attachments/{att['id']}")
    return blob.status_code, blob.json().get("sha256") == att["sha256"]


def test_n2_backup_restore_drill_on_synthetic_cloned_data(env, monkeypatch, tmp_path):
    """Operator drill (synthetic data only): what a backup/restore recovers by itself
    and what needs operator action. Writes a JSON record when OMNIA_FIX2_DRILL_RECORD
    is set (the fix2 runner sets it under logs/fix2)."""
    world, client, _notes, package = env
    record = []

    def note(step, observed, outcome):
        record.append({"step": step, "observed": observed, "outcome": outcome})

    a = harness.send_report(world, package, subject="A", body="alpha", attachment=b"a,1\n", filename="a.csv")
    b = harness.send_report(world, package, subject="B", body="beta", attachment=b"b,2\n", filename="b.csv")
    ra = keep(client, a, mutation="a").json()["ref"]
    rb = keep(client, b, mutation="b").json()["ref"]
    client.put(NOTES + f"/report-refs/{ra['id']}/annotation", json={"base_rev": 0, "text": "drill note"})
    store_id = json.loads(identity_file(world).read_text())["store_id"]
    notes_backup, inbox_backup = tmp_path / "bk-notes", tmp_path / "bk-inbox"
    shutil.copytree(world.notes_dir, notes_backup)
    _backup_inbox(world, inbox_backup)
    # Activity after the backup.
    c = harness.send_report(world, package, subject="C", body="gamma", attachment=b"c,3\n", filename="c.csv")
    rc = keep(client, c, mutation="c").json()["ref"]

    # 1. Restore that skipped dotfiles (identity lost).
    shutil.rmtree(world.notes_dir)
    shutil.copytree(notes_backup, world.notes_dir, ignore=shutil.ignore_patterns(".*"))
    rec = client.post(NOTES + "/report-refs/reconcile", json={})
    reads = _attachment_ok(client, ra["id"])
    assert rec.status_code == 503 and code(rec) == "notes_store_identity_missing" and reads == (200, True)
    note("restore_without_dotfiles", {"reconcile": [rec.status_code, code(rec)], "attachment_read": reads},
         "fails closed; reads work; OPERATOR ACTION: recover-identity with the store id named in the error")
    ok = client.post(NOTES + "/report-refs/recover-identity",
                     json={"store_id": current(rec)["store_ids"][0], "confirm": "restore_original_identity"})
    assert ok.status_code == 200 and ok.json()["store_id"] == store_id
    age_holds(world)
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["orphan_holds_released"] == 1  # C's membership is not in this backup
    assert held(client, a) and held(client, b) and not held(client, c)
    assert client.get(NOTES + f"/report-refs/{ra['id']}").json()["annotation"]["text"] == "drill note"
    note("recover_identity_then_reconcile", {"orphans_released": summary["orphan_holds_released"],
                                             "held": [held(client, x) for x in (a, b, c)]},
         "recovered: A/B memberships, annotation, holds and attachment bytes; C's post-backup membership "
         "is lost and its hold released after the grace period (report C itself remains in the Inbox)")

    # 2. Relocated copy.
    moved = tmp_path / "moved-notes"
    shutil.copytree(world.notes_dir, moved)
    monkeypatch.setenv("HERMES_NOTES_DIR", str(moved))
    rel = client.post(NOTES + "/report-refs/reconcile", json={})
    assert code(rel) == "notes_store_relocated"
    rebound = client.post(NOTES + "/report-refs/recover-identity",
                          json={"store_id": store_id, "confirm": "original_store_retired"})
    assert rebound.status_code == 200 and client.post(NOTES + "/report-refs/reconcile", json={}).status_code == 200
    note("relocated_copy", {"before": code(rel), "rebind": rebound.status_code},
         "fails closed until the operator confirms the original store is retired (never run both copies)")
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    shutil.rmtree(moved)

    # 3. Inbox restored to a backup OLDER than Notes (C does not exist there).
    rc2 = keep(client, c, mutation="c2").json()["ref"]
    _restore_inbox(world, inbox_backup)
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    dangling = [u for u in summary["unresolved"] if u["id"] == rc2["id"]]
    gone = client.get(NOTES + f"/report-refs/{rc2['id']}/report")
    assert dangling and dangling[0]["code"] == "not_found" and gone.status_code == 404
    assert held(client, a) and held(client, b) and _attachment_ok(client, rb["id"]) == (200, True)
    note("inbox_restored_older_than_notes", {"unresolved": dangling, "report": [gone.status_code, code(gone)]},
         "A/B intact; C's membership dangles and is REPORTED (never auto-deleted). OPERATOR ACTION: remove it "
         "(trash + purge with base_rev) or restore a newer Inbox backup")
    t = trashed(client, client.get(NOTES + f"/report-refs/{rc2['id']}").json())
    cleared = client.delete(NOTES + f"/report-refs/{rc2['id']}?base_rev={t['rev']}")
    assert cleared.status_code == 200 and cleared.json()["permanent"] is True

    # 4. Notes store lost entirely, no backup applied: a fresh identity is minted.
    shutil.rmtree(world.notes_dir)
    fresh = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    rev = inbox_detail(client, a["item_id"]).json()["state"]["revision"]
    stuck = desktop_delete(client, a["item_id"], rev)
    blind = client.post(NOTES + "/report-refs/recover-identity",
                        json={"store_id": store_id, "confirm": "restore_original_identity"})
    assert fresh["store_id"] != store_id and stuck.status_code == 409 and code(blind) in (
        "notes_store_identity_present", "recovery_evidence_missing")
    holders = sorted({h["holder"] for h in current(stuck)["retention"]["holds"]})
    note("notes_store_lost_without_restore", {"owner_delete": [stuck.status_code, code(stuck)], "holders": holders,
                                              "recover": [blind.status_code, code(blind)]},
         "NOT self-recoverable: old holds stay (reports stay retained, nothing dangles); no raw hold API. "
         "OPERATOR ACTION: restore the Notes backup (with refs/.store-id.json)")
    # 5. Operator restores the backup (with dotfiles): original identity and holds line up again.
    shutil.rmtree(world.notes_dir)
    shutil.copytree(notes_backup, world.notes_dir)
    age_holds(world)
    back = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert back["store_id"] == store_id and held(client, a) and held(client, b)
    note("full_restore_with_dotfiles", {"store_id_matches": back["store_id"] == store_id,
                                        "orphans_released": back["orphan_holds_released"]},
         "recovered by the backup alone")
    out = os.environ.get("OMNIA_FIX2_DRILL_RECORD")
    if out:
        Path(out).write_text(json.dumps(record, indent=2, sort_keys=True))
    assert len(record) == 6


# ==================================================== N3 membership writes ==

def test_n3_reader_grant_never_overwrites_or_purges_owner_memberships(env):
    """Probe test_rr_reader_grant_also_grants_mutation_of_owner_memberships flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]  # the OWNER keeps it
    client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": "owner private note"})
    grant(world, "worker")
    q = "?profile=worker"
    seen = client.get(NOTES + f"/report-refs{q}").json()["refs"]
    assert seen[0]["annotation"]["text"] == "owner private note" and seen[0]["placed_by_profile"] == "default"
    folder = client.post(NOTES + "/folders", json={"name": "W"}).json()
    denied = {
        "annotate": client.put(NOTES + f"/report-refs/{ref['id']}/annotation{q}", json={"base_rev": 1, "text": "x"}),
        "move": client.put(NOTES + f"/report-refs/{ref['id']}{q}", json={"base_rev": ref["rev"],
                                                                        "folder_id": folder["id"]}),
        "trash": client.delete(NOTES + f"/report-refs/{ref['id']}{q}&base_rev={ref['rev']}"),
        "restore": client.post(NOTES + f"/report-refs/{ref['id']}/restore{q}"),
        "owner_router_annotate": client.post(INBOX + f"/owner/desktop/items/{item['item_id']}/notebook/{ref['id']}"
                                             f"/annotation{q}", json={"intent": "state", "base_rev": 1, "text": "x"}),
        "owner_router_remove": client.post(INBOX + f"/owner/desktop/items/{item['item_id']}/notebook/{ref['id']}"
                                           f"/remove{q}", json={"intent": "state", "base_rev": ref["rev"]}),
    }
    assert {k: (r.status_code, code(r)) for k, r in denied.items()} == {
        k: (403, "membership_write_denied") for k in denied}
    assert current(denied["annotate"]) == {"placed_by_profile": "default", "action": "ask_store_owner"}
    t = trashed(client, ref)  # the owner trashes it; the grantee still cannot purge it
    purge = client.delete(NOTES + f"/report-refs/{ref['id']}{q}&base_rev={t['rev']}")
    owner_purge = client.post(INBOX + f"/owner/items/{item['item_id']}/notebook/{ref['id']}/purge{q}",
                              headers=INTENT, json={"base_rev": t["rev"]})
    assert (purge.status_code, code(purge)) == (403, "membership_write_denied")
    assert (owner_purge.status_code, code(owner_purge)) == (403, "membership_write_denied")
    assert client.post(NOTES + f"/trash/empty{q}").json()["report_refs_removed"] == 0
    after = client.get(NOTES + f"/report-refs/{ref['id']}").json()
    assert after["annotation"]["text"] == "owner private note" and held(client, item)


def test_n3_grantee_manages_its_own_memberships_and_owner_manages_all(env):
    world, client, _notes, package = env
    grant(world, "worker")
    item = harness.send_report(world, package)
    q = "?profile=worker"
    mine = keep(client, item, profile="worker", mutation="w1").json()["ref"]
    assert mine["placed_by_profile"] == "worker"
    assert client.put(NOTES + f"/report-refs/{mine['id']}/annotation{q}",
                      json={"base_rev": 0, "text": "worker note"}).status_code == 200
    t = trashed(client, mine, profile="worker")
    assert client.post(NOTES + f"/report-refs/{mine['id']}/restore{q}").status_code == 200
    t = trashed(client, client.get(NOTES + f"/report-refs/{mine['id']}{q}").json(), profile="worker")
    assert client.delete(NOTES + f"/report-refs/{mine['id']}{q}&base_rev={t['rev']}").json()["hold_released"] is True
    # The owner may mutate every membership of its store, including a grantee's.
    theirs = keep(client, item, profile="worker", mutation="w2").json()["ref"]
    assert client.put(NOTES + f"/report-refs/{theirs['id']}/annotation",
                      json={"base_rev": 0, "text": "owner edit"}).status_code == 200
    t = trashed(client, theirs)
    assert client.delete(NOTES + f"/report-refs/{theirs['id']}?base_rev={t['rev']}").json()["hold_released"] is True
    assert not held(client, item)


def test_n3_keeping_an_owner_kept_report_never_grants_ownership(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    owner_ref = keep(client, item, mutation="o1").json()["ref"]
    grant(world, "worker")
    again = keep(client, item, profile="worker", mutation="w1").json()
    assert again["status"] == "existing" and again["ref"]["id"] == owner_ref["id"]
    assert again["ref"]["placed_by_profile"] == "default"
    replay = keep(client, item, profile="worker", mutation="o1").json()  # owner's own mutation id
    assert replay["status"] == "replayed" and replay["ref"]["placed_by_profile"] == "default"
    write = client.put(NOTES + f"/report-refs/{owner_ref['id']}/annotation?profile=worker",
                       json={"base_rev": 0, "text": "mine now?"})
    assert (write.status_code, code(write)) == (403, "membership_write_denied")


def test_n3_existing_refs_are_attributed_from_the_hold_not_the_caller(env):
    """Records written before F2 carry no placed_by_profile: the Inbox hold decides."""
    world, client, notes_api, package = env
    grant(world, "worker")
    item = harness.send_report(world, package)
    by_worker = keep(client, item, profile="worker", mutation="w1").json()["ref"]
    by_owner = keep(client, item, mutation="o1", folder=client.post(
        NOTES + "/folders", json={"name": "F"}).json()["id"]).json()["ref"]
    for rid in (by_worker["id"], by_owner["id"]):
        path = world.notes_dir / "refs" / f"{rid}.json"
        data = json.loads(path.read_text())
        data.pop("placed_by_profile")
        notes_api.core.atomic_write(path, data)
    q = "?profile=worker"
    ok = client.put(NOTES + f"/report-refs/{by_worker['id']}/annotation{q}", json={"base_rev": 0, "text": "w"})
    no = client.put(NOTES + f"/report-refs/{by_owner['id']}/annotation{q}", json={"base_rev": 0, "text": "w"})
    assert ok.status_code == 200 and (no.status_code, code(no)) == (403, "membership_write_denied")
    # A pre-F2 hold without attribution is the owner's (fail closed for grantees).
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("UPDATE holds SET placed_by_profile=NULL")
    db.commit()
    db.close()
    late = client.put(NOTES + f"/report-refs/{by_worker['id']}/annotation{q}", json={"base_rev": 1, "text": "w2"})
    assert (late.status_code, code(late)) == (403, "membership_write_denied")
    assert client.put(NOTES + f"/report-refs/{by_worker['id']}/annotation",
                      json={"base_rev": 1, "text": "owner"}).status_code == 200


# ================================================= N4 device keys on Notes ==

def test_n4_inbox_device_keys_are_refused_on_notes_report_routes(env):
    """Probe test_rr_inbox_device_key_is_accepted_on_notes_namespace flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    key = harness.pair_device(world, package, "default", "phone-x")
    world.settings["default"]["accepts_legacy"] = False
    for headers in ({"X-Omnia-Device-Key": key}, {"Authorization": f"OmniaDevice {key}"}):
        kept = keep(client, item, headers=headers)
        assert (kept.status_code, code(kept)) == (403, "device_key_not_accepted_on_notes")
        assert kept.json()["detail"]["action"] == "use_inbox_namespace"
    assert holds(world) == []  # nothing was placed
    # The proper iOS path: owner-bound Inbox key on the Inbox notebook API.
    phone = client.post(INBOX + f"/items/{item['item_id']}/notebook", headers={**INTENT, "X-Omnia-Device-Key": key},
                        json={"content_digest": item["content_digest"], "client_mutation_id": "ios-1"})
    assert phone.status_code == 200
    rid = phone.json()["ref"]["id"]
    dk = {"X-Omnia-Device-Key": key}
    listed = client.get(NOTES + "/report-refs", headers=dk).json()
    assert listed["refs"] == [] and [(r["id"], r["code"], r["status"]) for r in listed["restricted"]] == [
        (rid, "device_key_not_accepted_on_notes", 403)]
    for response in (client.get(NOTES + f"/report-refs/{rid}/report", headers=dk),
                     client.get(NOTES + f"/report-refs/{rid}", headers=dk),
                     client.post(NOTES + "/report-refs/reconcile", json={}, headers=dk)):
        assert (response.status_code, code(response)) == (403, "device_key_not_accepted_on_notes")
    summaries = client.get(NOTES + "/report-refs/summaries", headers=dk).json()["summaries"]
    assert summaries == [{"id": rid, "available": False, "code": "device_key_not_accepted_on_notes"}]
    # Personal notes acquire no credential requirement (header ignored there).
    note = client.post(NOTES + "/notes", json={"html": "<div>personal</div>"}, headers=dk)
    state = client.get(NOTES + "/state", headers=dk).json()
    assert note.status_code == 200 and [n["id"] for n in state["notes"]] == [note.json()["id"]]
    assert book_ids(client, dk) == [rid]


def book_ids(client, headers):
    return [m["id"] for m in client.get(INBOX + "/notebook", headers=headers).json()["memberships"]]


# ======================================================= N5 folder delete ==

def test_n5_unadmitted_folder_delete_moves_memberships_without_trashing(env, monkeypatch):
    """Probe test_rr_notes_only_folder_delete_trashes_unreadable_owner_membership flipped;
    child folders included, and later expiry cannot complete an unauthorized deletion."""
    world, client, notes_api, package = env
    parent = client.post(NOTES + "/folders", json={"name": "Ops"}).json()
    child = client.post(NOTES + "/folders", json={"name": "Child", "parent_id": parent["id"]}).json()
    item = harness.send_report(world, package)
    ref = keep(client, item, folder=child["id"]).json()["ref"]
    client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": "keep me"})
    out = client.delete(NOTES + f"/folders/{parent['id']}?profile=other").json()
    assert out["report_refs_trashed"] == 0 and out["report_refs_moved"] == 1
    after = client.get(NOTES + f"/report-refs/{ref['id']}").json()
    assert after["deleted_at"] is None and after["folder_id"] == "notes"
    assert after["annotation"]["text"] == "keep me" and held(client, item)
    restricted = client.get(NOTES + "/report-refs?profile=other").json()
    assert restricted["refs"] == [] and [r["id"] for r in restricted["restricted"]] == [ref["id"]]
    assert "keep me" not in json.dumps(restricted)
    # Later expiry: nothing to expire, nothing released.
    monkeypatch.setattr(notes_api.core, "TRASH_RETENTION_S", -1)
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["expired"] == 0 and held(client, item)
    assert client.get(NOTES + f"/report-refs/{ref['id']}").status_code == 200


def test_n5_grantee_folder_delete_trashes_only_its_own_memberships(env):
    world, client, _notes, package = env
    grant(world, "worker")
    folder = client.post(NOTES + "/folders", json={"name": "Shared"}).json()
    item = harness.send_report(world, package)
    owners = keep(client, item, mutation="o1", folder=folder["id"]).json()["ref"]
    other_item = harness.send_report(world, package, subject="W", body="w", attachment=None)
    workers = keep(client, other_item, profile="worker", mutation="w1", folder=folder["id"]).json()["ref"]
    out = client.delete(NOTES + f"/folders/{folder['id']}?profile=worker").json()
    assert (out["report_refs_trashed"], out["report_refs_moved"]) == (1, 1)
    assert client.get(NOTES + f"/report-refs/{owners['id']}").json()["deleted_at"] is None
    assert client.get(NOTES + f"/report-refs/{workers['id']}").json()["deleted_at"] is not None
    # The owner's own folder delete keeps the existing rule (trash, holds kept).
    folder2 = client.post(NOTES + "/folders", json={"name": "Mine"}).json()
    client.put(NOTES + f"/report-refs/{owners['id']}", json={"base_rev": client.get(
        NOTES + f"/report-refs/{owners['id']}").json()["rev"], "folder_id": folder2["id"]})
    mine = client.delete(NOTES + f"/folders/{folder2['id']}").json()
    assert (mine["report_refs_trashed"], mine["report_refs_moved"]) == (1, 0) and held(client, item)


# ================================================= N6 narrow skew checks ==

def test_n6_genuine_bug_is_not_reported_as_counterpart_skew(env, monkeypatch):
    world, client, _notes, package = env
    ref = keep(client, harness.send_report(world, package)).json()["ref"]
    bridge = harness.inbox_module(package, "bridge")

    def bug(*_a, **_k):
        raise TypeError("genuine bug")
    with monkeypatch.context() as m:
        m.setattr(bridge, "candidates", bug)
        with pytest.raises(TypeError):
            client.get(NOTES + f"/report-refs/{ref['id']}/report")
    # A real skew (missing entry point) is still the typed 503.
    with monkeypatch.context() as m:
        m.setattr(sys.modules[package], "api", SimpleNamespace(), raising=False)
        skew = client.get(NOTES + f"/report-refs/{ref['id']}/report")
    assert skew.status_code == 503 and skew.json()["detail"] == {"code": "inbox_bridge_unavailable",
                                                                 "reason": "counterpart_incompatible"}


def test_n6_inbox_side_genuine_bug_in_membership_call_is_not_masked(env, monkeypatch):
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    client.get(INBOX + f"/items/{item['item_id']}/notebook")  # Inbox side loads its RefStore module
    loaded = [m for name, m in sys.modules.items() if name.startswith("_hermes_notes_refs_")]
    assert loaded

    def bug(self, *a, **k):
        raise TypeError("genuine bug")
    with monkeypatch.context() as m:
        for module in loaded:
            m.setattr(module.RefStore, "annotate", bug)
        with pytest.raises(TypeError):
            client.post(INBOX + f"/desktop/items/{item['item_id']}/notebook/{ref['id']}/annotation",
                        json={"intent": "state", "base_rev": 0, "text": "x"})
