"""Finish-round regressions: backend gate findings G1-G7, the archived-report
search root, and Notes without Omnia Inbox. Real routers of both plugins."""
import json
import shutil
import sqlite3

import pytest

import harness
from harness import INBOX, NOTES
from test_inbox_bridge import desktop_delete, inbox_detail, keep


def code(response):
    body = response.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail.get("code") if isinstance(detail, dict) else body.get("code")


def current(response):
    return response.json()["detail"].get("current")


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


def ident(world, d=None):
    return (d or world.notes_dir) / "refs" / ".store-id.json"


def trashed(client, ref, profile="default"):
    out = client.delete(NOTES + f"/report-refs/{ref['id']}?profile={profile}&base_rev={ref['rev']}")
    assert out.status_code == 200 and out.json()["permanent"] is False, out.text
    return out.json()["ref"]


def unattribute_and_drop_holds(world, notes_api, ref):
    p = world.notes_dir / "refs" / f"{ref['id']}.json"
    data = json.loads(p.read_text())
    data.pop("placed_by_profile")
    notes_api.core.atomic_write(p, data)
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("DELETE FROM holds")
    db.commit()
    db.close()


# ------------------------------------------------------------------ G1 ------

def test_g1_recover_identity_refuses_ambiguous_mixed_store_ids(env, monkeypatch, tmp_path):
    world, client, _notes, package = env
    a_item = harness.send_report(world, package)
    a_ref = keep(client, a_item).json()["ref"]
    a_id = json.loads(ident(world).read_text())["store_id"]
    # Live store B with two memberships; one of its records lands in A (partial restore/merge).
    b_dir = tmp_path / "store-b"
    monkeypatch.setenv("HERMES_NOTES_DIR", str(b_dir))
    b_items = [harness.send_report(world, package, subject=f"B{i}", body=f"b{i}", attachment=None) for i in range(2)]
    b_refs = [keep(client, it, mutation=f"b{i}").json()["ref"] for i, it in enumerate(b_items)]
    b_id = json.loads(ident(world, b_dir).read_text())["store_id"]
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    shutil.copy(b_dir / "refs" / f"{b_refs[0]['id']}.json", world.notes_dir / "refs" / f"{b_refs[0]['id']}.json")
    ident(world).unlink()

    url = NOTES + "/report-refs/recover-identity"
    for sid in (b_id, a_id):
        r = client.post(url, json={"store_id": sid, "confirm": "restore_original_identity"})
        assert (r.status_code, code(r)) == (409, "recovery_evidence_ambiguous"), r.text
        assert current(r)["store_ids"] == sorted([a_id, b_id])
        assert current(r)["ref_counts"] == {a_id: 1, b_id: 1}
    assert not ident(world).exists()
    # Nothing was released: B's other membership is still held and still resolves.
    age_holds(world)
    assert client.post(NOTES + "/report-refs/reconcile", json={}).status_code == 503
    assert held(client, b_items[1])
    rev = inbox_detail(client, b_items[1]["item_id"]).json()["state"]["revision"]
    assert desktop_delete(client, b_items[1]["item_id"], rev).status_code == 409
    monkeypatch.setenv("HERMES_NOTES_DIR", str(b_dir))
    assert client.get(NOTES + f"/report-refs/{b_refs[1]['id']}/report").status_code == 200
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    # Once the other store's record is moved aside, A's own id is recoverable.
    (world.notes_dir / "refs" / f"{b_refs[0]['id']}.json").unlink()
    ok = client.post(url, json={"store_id": a_id, "confirm": "restore_original_identity"})
    assert ok.status_code == 200 and ok.json()["store_id"] == a_id
    assert client.get(NOTES + f"/report-refs/{a_ref['id']}").json()["phase"] == "active"


# ------------------------------------------------------------------ G7 ------

def test_g7_unrelated_profile_cannot_recover_shared_store_identity(env):
    world, client, _notes, package = env
    keep(client, harness.send_report(world, package))
    sid = json.loads(ident(world).read_text())["store_id"]
    ident(world).unlink()
    body = {"store_id": sid, "confirm": "restore_original_identity"}
    other = client.post(NOTES + "/report-refs/recover-identity?profile=other", json=body)
    assert (other.status_code, code(other)) == (403, "identity_recovery_requires_store_owner")
    assert not ident(world).exists()
    owner = client.post(NOTES + "/report-refs/recover-identity", json=body)
    assert owner.status_code == 200 and owner.json()["store_id"] == sid


# ------------------------------------------------------------- G2 / G3 ------

def test_g2_grantee_reconcile_cannot_reattribute_unattributed_owner_membership(env):
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": "owner text"})
    unattribute_and_drop_holds(world, notes_api, ref)
    grant(world, "worker")
    q = "?profile=worker"
    rec = client.post(NOTES + f"/report-refs/reconcile{q}", json={})
    assert (rec.status_code, code(rec)) == (403, "reconcile_requires_store_owner")
    assert holds(world) == []
    write = client.put(NOTES + f"/report-refs/{ref['id']}/annotation{q}", json={"base_rev": 1, "text": "x"})
    assert (write.status_code, code(write)) == (403, "membership_write_denied")
    # The owner's reconcile restores the hold under the owner's attribution.
    owner = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert owner["holds_restored"] == 1 and [h[2] for h in holds(world)] == ["default"]
    again = client.put(NOTES + f"/report-refs/{ref['id']}/annotation{q}", json={"base_rev": 1, "text": "x"})
    assert (again.status_code, code(again)) == (403, "membership_write_denied")


def test_g3_grantee_reconcile_does_not_expire_owner_trash(env, monkeypatch):
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": "owner text"})
    trashed(client, ref)
    grant(world, "worker")
    monkeypatch.setattr(notes_api.core, "TRASH_RETENTION_S", -1)  # stand-in for 30 days elapsed
    r = client.post(NOTES + "/report-refs/reconcile?profile=worker", json={})
    assert (r.status_code, code(r)) == (403, "reconcile_requires_store_owner")
    after = client.get(NOTES + f"/report-refs/{ref['id']}")
    assert after.status_code == 200 and after.json()["annotation"]["text"] == "owner text"
    assert held(client, item)
    # Expiry is still performed by the owner's maintenance.
    owner = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert owner["expired"] == 1 and client.get(NOTES + f"/report-refs/{ref['id']}").status_code == 404


# ------------------------------------------------------------------ G4 ------

def test_g4_annotation_edited_while_trashed_fences_purge(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    t = trashed(client, ref)
    edit = client.put(NOTES + f"/report-refs/{ref['id']}/annotation",
                      json={"base_rev": 0, "text": "written after trashing on device B"})
    assert edit.status_code == 200 and edit.json()["rev"] == t["rev"] + 1
    stale = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={t['rev']}")
    assert (stale.status_code, code(stale)) == (409, "stale_revision")
    kept = client.get(NOTES + f"/report-refs/{ref['id']}").json()
    assert kept["annotation"]["text"] == "written after trashing on device B"
    final = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={kept['rev']}")
    assert final.status_code == 200 and final.json()["permanent"] is True


# ------------------------------------------------------------------ G5 ------

def test_g5_notes_delete_non_integer_base_rev_is_typed_400(env):
    world, client, _notes, package = env
    ref = keep(client, harness.send_report(world, package)).json()["ref"]
    for bad in ("abc", "true", "2.0", "1e3", ""):
        r = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={bad}")
        assert (r.status_code, code(r)) == (400, "invalid_base_rev"), (bad, r.text)
    assert client.get(NOTES + f"/report-refs/{ref['id']}").json()["deleted_at"] is None
    t = trashed(client, ref)
    for bad in ("abc", "true"):
        r = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={bad}")
        assert (r.status_code, code(r)) == (400, "invalid_base_rev")
    neg = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev=-1")
    assert (neg.status_code, code(neg)) == (409, "stale_revision")
    ok = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={t['rev']}")
    assert ok.status_code == 200 and ok.json()["permanent"] is True


# ------------------------------------------------------------------ G6 ------

def test_g6_reconcile_surfaces_genuine_bug_and_keeps_typed_errors(env, monkeypatch):
    world, client, _notes, package = env
    keep(client, harness.send_report(world, package))
    bridge = harness.inbox_module(package, "bridge")

    def bug(self, *a, **k):
        raise TypeError("genuine bug")
    with monkeypatch.context() as m:
        m.setattr(bridge.Scope, "holds", bug)
        with pytest.raises(TypeError):
            client.post(NOTES + "/report-refs/reconcile", json={})

    def typed(self, *a, **k):
        raise bridge.BridgeError("hold_listing_incomplete", 503)
    with monkeypatch.context() as m:
        m.setattr(bridge.Scope, "holds", typed)
        r = client.post(NOTES + "/report-refs/reconcile", json={})
    assert (r.status_code, code(r)) == (503, "hold_listing_incomplete")


def test_g6_attribution_lookup_surfaces_genuine_bug(env, monkeypatch):
    world, client, notes_api, package = env
    grant(world, "worker")
    item = harness.send_report(world, package)
    ref = keep(client, item, profile="worker", mutation="w").json()["ref"]
    p = world.notes_dir / "refs" / f"{ref['id']}.json"
    data = json.loads(p.read_text())
    data.pop("placed_by_profile")
    notes_api.core.atomic_write(p, data)
    bridge = harness.inbox_module(package, "bridge")
    url = NOTES + f"/report-refs/{ref['id']}/annotation?profile=worker"
    with monkeypatch.context() as m:
        m.setattr(bridge.Scope, "holds", lambda self, *a, **k: (_ for _ in ()).throw(TypeError("bug")))
        with pytest.raises(TypeError):
            client.put(url, json={"base_rev": 0, "text": "x"})
    with monkeypatch.context() as m:
        m.setattr(bridge.Scope, "holds",
                  lambda self, *a, **k: (_ for _ in ()).throw(bridge.BridgeError("hold_listing_incomplete", 503)))
        r = client.put(url, json={"base_rev": 0, "text": "x"})
    assert (r.status_code, code(r)) == (503, "membership_attribution_unavailable")


# ---------------------------------------------------- archived search root --

def _archive(client, item):
    rev = inbox_detail(client, item["item_id"]).json()["state"]["revision"]
    r = client.post(INBOX + f"/desktop/items/{item['item_id']}/state",
                    json={"intent": "state", "expected_revision": rev, "client_mutation_id": "arch-" + item["item_id"],
                          "archived": True})
    assert r.status_code == 200 and r.json()["state"]["archived"] is True


def test_typed_search_finds_archived_kept_report(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package, subject="Weekly metrics", body="zebracorn weekly numbers")
    ref = keep(client, item).json()["ref"]
    _archive(client, item)
    typed = client.get(NOTES + "/search?q=zebracorn&types=true").json()
    assert [(r["id"], r["matched"]) for r in typed["results"] if r["type"] == "report_ref"] == [(ref["id"], ["report"])]
    assert typed["report_search"]["status"] == "ok"
    health = client.get(NOTES + "/health").json()
    assert health["features"]["search_archived"] == 1
    assert "search_archived" in health["inbox_bridge"]["features"]


def test_typed_search_never_claims_complete_without_archived_counterpart(env, monkeypatch):
    world, client, _notes, package = env
    item = harness.send_report(world, package, body="zebracorn weekly numbers")
    keep(client, item)
    bridge = harness.inbox_module(package, "bridge")
    monkeypatch.setattr(bridge, "FEATURES", tuple(f for f in bridge.FEATURES if f != "search_archived"))
    typed = client.get(NOTES + "/search?q=zebracorn&types=true").json()
    assert typed["report_search"]["status"] != "ok"
    assert [(s["status"], s.get("code")) for s in typed["report_search"]["stores"]] == [
        ("truncated", "archived_not_searched")]


def test_search_ids_bound_spans_both_views(env):
    world, client, _notes, package = env
    items = [harness.send_report(world, package, subject=f"S{i}", body=f"zebracorn {i}", attachment=None)
             for i in range(3)]
    _archive(client, items[0])
    bridge = harness.inbox_module(package, "bridge")
    store = harness.owner_store(world, package)

    class Fake:
        _call = staticmethod(lambda method, *a, **k: method(*a, **k))
    Fake.store = store
    ids, complete = bridge.Scope.search_ids(Fake, "zebracorn", page_size=1)
    assert sorted(ids) == sorted(i["item_id"] for i in items) and complete is True
    ids, complete = bridge.Scope.search_ids(Fake, "zebracorn", page_size=1, limit=2)
    assert len(ids) == 2 and complete is False
    ids, complete = bridge.Scope.search_ids(Fake, "zebracorn", page_size=5, limit=3)
    assert len(ids) == 3 and complete is True


# ------------------------------------------------- Notes without Omnia Inbox --

def test_notes_works_when_omnia_inbox_is_not_installed(env):
    world, client, _notes, _package = env
    for home in world.homes.values():
        (home / "plugins" / "omnia-inbox").unlink()
    world.enabled = {name: ["hermes-notes"] for name in world.homes}
    health = client.get(NOTES + "/health").json()
    assert health["ok"] is True and health["inbox_bridge"] == {
        "status": "unavailable", "code": "counterpart_disabled", "bridge_api": None}
    note = client.post(NOTES + "/notes", json={"html": "<div>zebracorn personal</div>"})
    assert note.status_code == 200
    state = client.get(NOTES + "/state").json()
    assert state["report_refs"] == [] and state["report_refs_restricted"] == []
    typed = client.get(NOTES + "/search?q=zebracorn&types=true").json()
    assert typed["results"] == [{"type": "note", "id": note.json()["id"]}]
    assert typed["report_search"] == {"status": "not_needed", "stores": []}
    assert client.get(NOTES + "/report-refs").json()["refs"] == []
    assert client.get(NOTES + "/report-refs/summaries").json()["summaries"] == []
    assert client.post(NOTES + "/trash/empty").status_code == 200
    folder = client.post(NOTES + "/folders", json={"name": "F"}).json()
    assert client.delete(NOTES + f"/folders/{folder['id']}").status_code == 200
    # Enabled in config but not installed: a typed fail-closed code, never a crash.
    world.enabled = {name: ["hermes-notes", "omnia-inbox"] for name in world.homes}
    assert client.get(NOTES + "/health").json()["inbox_bridge"]["code"] == "counterpart_missing"
    kept = client.post(NOTES + "/report-refs", json={"item_id": "x", "content_digest": "0" * 64,
                                                     "client_mutation_id": "k"})
    assert kept.status_code == 404 and kept.json()["detail"] == {"code": "inbox_bridge_unavailable",
                                                                 "reason": "counterpart_missing"}


# ------------------------------------------------- bridge regressions --

def test_a4_long_base_rev_is_typed_400(env):
    world, client, _notes, package = env
    ref = keep(client, harness.send_report(world, package)).json()["ref"]
    for bad in ("a" * 40, "1" * 33):
        r = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={bad}")
        assert (r.status_code, code(r)) == (400, "invalid_base_rev"), (bad, r.text)
    assert client.get(NOTES + f"/report-refs/{ref['id']}").json()["deleted_at"] is None


def _unattributed_worker_ref(world, client, notes_api, package, **kw):
    grant(world, "worker")
    ref = keep(client, harness.send_report(world, package), profile="worker", mutation="w", **kw).json()["ref"]
    p = world.notes_dir / "refs" / f"{ref['id']}.json"
    data = json.loads(p.read_text())
    data.pop("placed_by_profile")
    notes_api.core.atomic_write(p, data)
    return ref


def test_a5_folder_delete_and_trash_empty_fail_closed_on_uncoded_attribution_error(env, monkeypatch):
    world, client, notes_api, package = env
    folder = client.post(NOTES + "/folders", json={"name": "F"}).json()
    ref = _unattributed_worker_ref(world, client, notes_api, package, folder=folder["id"])
    bridge = harness.inbox_module(package, "bridge")
    monkeypatch.setattr(bridge.Scope, "holds", lambda self, *a, **k: (_ for _ in ()).throw(OSError("disk")))
    out = client.delete(NOTES + f"/folders/{folder['id']}?profile=worker")
    assert out.status_code == 200 and (out.json()["report_refs_trashed"], out.json()["report_refs_moved"]) == (0, 1)
    after = json.loads((world.notes_dir / "refs" / f"{ref['id']}.json").read_text())
    assert after["folder_id"] == notes_api.core.DEFAULT_FOLDER_ID and after["deleted_at"] is None
    # trash-empty: a trashed membership whose attribution cannot be read is skipped, never released.
    after["deleted_at"] = 1
    notes_api.core.atomic_write(world.notes_dir / "refs" / f"{ref['id']}.json", after)
    assert client.post(NOTES + "/trash/empty?profile=worker").status_code == 200
    assert (world.notes_dir / "refs" / f"{ref['id']}.json").exists()
    assert json.loads((world.notes_dir / "refs" / f"{ref['id']}.json").read_text()).get("phase") == "active"


def test_a2_grantee_keep_of_unattributed_pending_membership_grants_no_write(env):
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    p = world.notes_dir / "refs" / f"{ref['id']}.json"
    data = json.loads(p.read_text())
    data.pop("placed_by_profile")
    data["phase"] = "pending_hold"
    notes_api.core.atomic_write(p, data)
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("DELETE FROM holds")
    db.commit()
    db.close()
    grant(world, "worker")
    k = keep(client, item, profile="worker", mutation="w")
    assert (k.status_code, code(k)) == (403, "membership_write_denied"), k.text
    assert holds(world) == []
    w = client.put(NOTES + f"/report-refs/{ref['id']}/annotation?profile=worker", json={"base_rev": 0, "text": "x"})
    assert (w.status_code, code(w)) == (403, "membership_write_denied")
    # The owner's keep still finishes it, attributed to the owner.
    assert keep(client, item, mutation="o").status_code == 200
    assert [h[2] for h in holds(world)] == ["default"]
