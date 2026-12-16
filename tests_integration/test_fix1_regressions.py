"""Fix round F1 regressions for the Notes <-> Inbox bridge (review F1, F2, F5, F8, F9, F10).

Real production routers of both plugins, real stores, real per-profile config,
real send path and pairing; only the outer dashboard gate is the shared
fixture (see harness.py). Each test flips one reviewer probe or pins a repaired
contract surface.
"""
import json
import shutil
import sqlite3
import sys
from types import SimpleNamespace

import harness
from harness import INBOX, INTENT, NOTES
from test_inbox_bridge import desktop_delete, inbox_detail, keep


def code(response):
    """Inbox namespace returns identity errors (device_not_paired) top-level."""
    body = response.json()
    return body.get("code") or (body.get("detail") or {}).get("code")


def grant(world, *profiles):
    world.settings["default"]["notebook_reader_profiles"] = list(profiles)


def age_holds(world):
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("UPDATE holds SET created_at=1")
    db.commit()
    db.close()


# ------------------------------------------------------------- F2 grants --

def test_f2_sender_allowlist_never_grants_reading(env):
    """Probe test_probe_sender_allowlist_is_the_reader_grant flipped."""
    world, client, _notes, package = env
    owner_only = harness.send_report(world, package, subject="Owner private", body="owner-only body")
    world.settings["default"]["allowed_sender_profiles"] = ["worker"]  # send right only
    denied = keep(client, owner_only, profile="worker", mutation="w1")
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "reader_profile_denied"
    caps = client.get(INBOX + "/capabilities?profile=worker").json()["owner_routing"]
    assert caps["owner_profile_name"] == "default" and caps["reader_granted"] is False
    assert client.get(NOTES + "/health?profile=worker").json()["inbox_bridge"]["reader_granted"] is False
    # Explicit reader grant, independent of the sender allowlist (now empty).
    world.settings["default"]["allowed_sender_profiles"] = []
    grant(world, "worker")
    kept = keep(client, owner_only, profile="worker", mutation="w1")
    assert kept.status_code == 200, kept.text
    assert client.get(INBOX + "/capabilities?profile=worker").json()["owner_routing"]["reader_granted"] is True
    retention = inbox_detail(client, owner_only["item_id"]).json()["retention"]
    assert retention["placed_by_profiles"] == ["worker"]
    # Revoking the grant revokes reading (sender rights play no part).
    grant(world)
    gone = client.get(NOTES + f"/report-refs/{kept.json()['ref']['id']}/report?profile=worker")
    assert gone.status_code == 403 and gone.json()["detail"]["code"] == "reader_profile_denied"
    # The owner itself never needs a grant.
    assert client.get(NOTES + f"/report-refs/{kept.json()['ref']['id']}/report").status_code == 200


# ----------------------------------------- F5 admission and pending state --

def test_f5_notes_only_scope_cannot_mutate_or_strand_owner_membership(env):
    """Probe test_probe_unadmitted_notes_scope_strands_owner_item_retained flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    rid = ref["id"]
    for method, path, body in (("DELETE", f"/report-refs/{rid}?profile=other", None),
                               ("POST", f"/report-refs/{rid}/restore?profile=other", None),
                               ("PUT", f"/report-refs/{rid}?profile=other", {"base_rev": ref["rev"], "pinned": True}),
                               ("PUT", f"/report-refs/{rid}/annotation?profile=other", {"base_rev": 0, "text": "x"}),
                               ("GET", f"/report-refs/{rid}?profile=other", None)):
        response = client.request(method, NOTES + path, json=body)
        assert response.status_code == 403 and response.json()["detail"]["code"] == "reference_out_of_scope", path
    # 'other' sees only a typed, content-free stub; never the annotation/folder.
    listed = client.get(NOTES + "/report-refs?profile=other").json()
    assert listed["refs"] == [] and listed["restricted"] == [
        {"id": rid, "inbox_profile_id": ref["ref"]["inbox_profile_id"], "code": "reference_out_of_scope",
         "status": 403}]
    assert client.get(NOTES + "/state?profile=other").json()["report_refs_restricted"][0]["id"] == rid
    # The owner still sees and can manage its membership; nothing was stranded.
    view = client.get(INBOX + f"/items/{item['item_id']}/notebook").json()
    assert [m["id"] for m in view["memberships"]] == [rid] and view["memberships"][0]["deleted_at"] is None
    emptied = client.post(NOTES + "/trash/empty?profile=other").json()
    assert emptied["report_refs_removed"] == 0
    assert client.get(NOTES + f"/report-refs/{rid}").status_code == 200


def test_f5_get_state_is_not_destructive_and_desktop_errors_are_typed(env, monkeypatch):
    """Probe test_probe_device_only_owner_desktop_cannot_release_hold flipped.

    Fix round 2 (N4): device keys are refused on Notes report routes, so the
    device-held flow uses the Inbox notebook API (the proper iOS path) and the
    admitted maintenance runs with dashboard admission."""
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    key = harness.pair_device(world, package, "default", "phone-d")
    dk = {"X-Omnia-Device-Key": key}
    ref = client.post(INBOX + f"/items/{item['item_id']}/notebook", headers={**INTENT, **dk},
                      json={"content_digest": item["content_digest"], "client_mutation_id": "k1"}).json()["ref"]
    world.settings["default"]["accepts_legacy"] = False
    # Desktop (no device key): typed refusal, ref stays visible as a restricted row.
    trash = client.delete(NOTES + f"/report-refs/{ref['id']}")
    assert trash.status_code == 401 and trash.json()["detail"]["code"] == "device_not_paired"
    restricted = client.get(NOTES + "/report-refs").json()["restricted"]
    assert restricted == [{"id": ref["id"], "inbox_profile_id": ref["ref"]["inbox_profile_id"],
                           "code": "device_not_paired", "status": 401}]
    annotation = client.put(NOTES + f"/report-refs/{ref['id']}/annotation", json={"base_rev": 0, "text": "nope"})
    assert annotation.status_code == 401
    # Trash with the device key (Inbox API), then 30 days pass: GET /state never purges.
    removed = client.request("DELETE", INBOX + f"/items/{item['item_id']}/notebook/{ref['id']}",
                             headers={**INTENT, **dk}, json={"base_rev": ref["rev"]})
    assert removed.status_code == 200 and removed.json()["permanent"] is False
    monkeypatch.setattr(notes_api.core, "TRASH_RETENTION_S", -1)
    client.get(NOTES + "/state")
    client.get(NOTES + "/state", headers=dk)
    after = client.get(INBOX + f"/items/{item['item_id']}/notebook", headers=dk).json()["memberships"][0]
    assert after["deleted_at"] is not None and after["phase"] == "active"
    assert inbox_detail(client, item["item_id"], headers=dk).json()["retention"]["held"] is True
    # Expiry happens only in the admitted POST maintenance path, with a clear status.
    world.settings["default"]["accepts_legacy"] = True
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["expired"] == 1 and summary["released"] == 1
    assert inbox_detail(client, item["item_id"], headers=dk).json()["retention"]["held"] is False


def test_f5_failed_release_stays_visible_and_admitted_delete_completes_it(env, monkeypatch):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    trashed_rev = client.delete(NOTES + f"/report-refs/{ref['id']}").json()["ref"]["rev"]
    bridge = harness.inbox_module(package, "bridge")
    monkeypatch.setattr(bridge.Scope, "release_hold", lambda self, *a, **k: (_ for _ in ()).throw(
        bridge.BridgeError("storage_unavailable", 503)))
    purge = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={trashed_rev}").json()
    assert purge["hold_released"] is False and purge["pending"] == "release_hold"
    monkeypatch.undo()
    harness.environment(monkeypatch, world)
    # Visible in Recently Deleted with an explicit pending state (never hidden).
    listed = client.get(NOTES + "/report-refs").json()["refs"]
    assert [(r["id"], r["phase"], r["pending"]) for r in listed] == [(ref["id"], "releasing", "release_hold")]
    view = client.get(INBOX + f"/items/{item['item_id']}/notebook").json()
    assert view["memberships"][0]["phase"] == "releasing"
    # The admitted Inbox delete completes the pending release, then deletes.
    rev = inbox_detail(client, item["item_id"]).json()["state"]["revision"]
    deleted = desktop_delete(client, item["item_id"], rev)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True and deleted.json()["pending_releases_completed"] == 1
    assert client.get(NOTES + "/report-refs").json()["refs"] == []


def test_f10_item_retained_shows_visible_details(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    refused = desktop_delete(client, item["item_id"], 1)
    current = refused.json()["detail"]["current"]
    assert refused.status_code == 409 and current["action"] == "remove_from_notebook"
    assert [m["id"] for m in current["memberships"]] == [ref["id"]]
    assert current["retention"]["holds"][0]["hold_id"] == ref["id"]
    assert current["retention"]["holds"][0]["placed_by_profile"] == "default"


# -------------------------------------------------- F8 store namespaces --

def test_f8_two_notes_stores_cannot_release_each_others_holds(env, monkeypatch, tmp_path):
    """Probe test_probe_holder_namespace_is_shared_across_notes_stores flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    age_holds(world)
    monkeypatch.setenv("HERMES_NOTES_DIR", str(tmp_path / "second-notes-store"))
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["orphan_holds_released"] == 0 and summary["store_id"]
    second = keep(client, item, mutation="b1").json()["ref"]
    retention = inbox_detail(client, item["item_id"]).json()["retention"]
    assert retention["hold_count"] == 2 and len(retention["holders"]) == 2
    rev = inbox_detail(client, item["item_id"]).json()["state"]["revision"]
    assert desktop_delete(client, item["item_id"], rev).status_code == 409
    # Store B purging its own membership releases only B's hold.
    b_rev = client.delete(NOTES + f"/report-refs/{second['id']}").json()["ref"]["rev"]
    assert client.delete(NOTES + f"/report-refs/{second['id']}?base_rev={b_rev}").json()["hold_released"] is True
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    assert client.get(NOTES + f"/report-refs/{ref['id']}/report").status_code == 200
    assert inbox_detail(client, item["item_id"]).json()["retention"]["hold_count"] == 1


def test_f8_corrupt_or_relocated_store_identity_fails_safe(env, monkeypatch, tmp_path):
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    age_holds(world)
    identity = world.notes_dir / "refs" / ".store-id.json"
    assert json.loads(identity.read_text())["store_id"]
    # A copied/restored store at another path refuses hold mutations.
    copy = tmp_path / "copied-store"
    shutil.copytree(world.notes_dir, copy)
    monkeypatch.setenv("HERMES_NOTES_DIR", str(copy))
    moved = client.post(NOTES + "/report-refs/reconcile", json={})
    assert moved.status_code == 409 and moved.json()["detail"]["code"] == "notes_store_relocated"
    t_rev = client.delete(NOTES + f"/report-refs/{ref['id']}").json()["ref"]["rev"]  # reversible, hold-neutral
    purge = client.delete(NOTES + f"/report-refs/{ref['id']}?base_rev={t_rev}")
    assert purge.status_code == 409 and purge.json()["detail"]["code"] == "notes_store_relocated"
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    assert inbox_detail(client, item["item_id"]).json()["retention"]["hold_count"] == 1
    identity.write_text("{corrupt")
    broken = client.post(NOTES + "/report-refs/reconcile", json={})
    assert broken.status_code == 503 and broken.json()["detail"]["code"] == "notes_store_identity_corrupt"
    other = harness.send_report(world, package, subject="Other", body="Other body")
    assert keep(client, other, mutation="c1").json()["detail"]["code"] == "notes_store_identity_corrupt"
    assert inbox_detail(client, item["item_id"]).json()["retention"]["hold_count"] == 1
    assert client.get(NOTES + f"/report-refs/{ref['id']}/report").status_code == 200  # reads still work


def test_f8_legacy_unscoped_holds_are_adopted_by_their_own_store_only(env, monkeypatch, tmp_path):
    world, client, notes_api, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    store = harness.owner_store(world, package)
    # Pre-F8 data: the same membership held under the unscoped holder name.
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("UPDATE holds SET holder='hermes-notes'")
    db.execute("INSERT INTO holds(holder,hold_id,delivery_id,content_digest,created_at) VALUES "
               "('hermes-notes','r" + "e" * 32 + "',?,?,1)", (item["item_id"], item["content_digest"]))
    db.commit()
    db.close()
    monkeypatch.setenv("HERMES_NOTES_DIR", str(tmp_path / "unrelated-store"))
    other = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert other["legacy_holds_adopted"] == 0
    monkeypatch.setenv("HERMES_NOTES_DIR", str(world.notes_dir))
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert summary["legacy_holds_adopted"] == 1
    holders = {h["hold_id"]: h["holder"] for h in store.holds()["holds"]}
    assert holders[ref["id"]].startswith("hermes-notes-") and holders["r" + "e" * 32] == "hermes-notes"


# ------------------------------------------ F1 dangling after downgrade --

def test_f1_dangling_refs_and_holds_reconcile_as_unresolved(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    db = sqlite3.connect(world.default / "omnia-inbox" / "inbox.db")
    db.execute("UPDATE deliveries SET content=NULL, deleted=1 WHERE id=?", (item["item_id"],))  # v1.2.0-style
    db.commit()
    db.close()
    summary = client.post(NOTES + "/report-refs/reconcile", json={}).json()
    assert {"id": ref["id"], "phase": "active", "code": "item_deleted"} in summary["unresolved"]
    assert summary["holds_restored"] == 0
    assert client.get(NOTES + f"/report-refs/{ref['id']}/report").json()["detail"]["code"] == "report_deleted"


# --------------------------------------------- F9 owner-routed endpoints --

def test_f9_owner_routed_inbox_endpoints_behind_reader_grant(env):
    """Probe test_probe_profile_scoped_inbox_namespace_cannot_reach_owner_items flipped."""
    world, client, _notes, package = env
    item = harness.send_report(world, package, profile="worker")  # routed to the owner store
    iid = item["item_id"]
    q = "?profile=worker"
    # Own-profile routes are unchanged (worker's own store is empty).
    assert client.get(INBOX + f"/items/{iid}{q}").status_code == 404
    denied = client.get(INBOX + f"/owner/items/{iid}{q}")
    assert denied.status_code == 403 and code(denied) == "reader_profile_denied"
    grant(world, "worker")
    owner = client.get(INBOX + f"/owner{q}").json()
    assert owner["owner"]["profile_name"] == "default" and owner["reader_granted"] is True
    assert owner["source_profile_name"] == "worker" and owner["owner_configured"] is True
    detail = client.get(INBOX + f"/owner/items/{iid}{q}")
    assert detail.status_code == 200 and detail.json()["content_digest"] == item["content_digest"]
    listing = client.get(INBOX + f"/owner/items{q}&q=widgets").json()
    assert [i["id"] for i in listing["items"]] == [iid] and "reader_scan" not in listing
    att = detail.json()["attachments"][0]
    blob = client.get(INBOX + f"/owner/items/{iid}/attachments/{att['id']}{q}").json()
    assert blob["sha256"] == att["sha256"] and blob["owner"] == "omnia-inbox"
    assert client.get(INBOX + f"/owner/unread-count{q}").json()["count"] == 1
    assert client.get(INBOX + f"/owner/editions/policies{q}").status_code == 200
    # Desktop keep through the owner router (body intent; device keys refused).
    kept = client.post(INBOX + f"/owner/desktop/items/{iid}/notebook/keep{q}",
                       json={"intent": "state", "content_digest": item["content_digest"], "client_mutation_id": "d1"})
    assert kept.status_code == 200, kept.text
    rid = kept.json()["ref"]["id"]
    note = client.post(INBOX + f"/owner/desktop/items/{iid}/notebook/{rid}/annotation{q}",
                       json={"intent": "state", "base_rev": 0, "text": "worker note"})
    assert note.status_code == 200 and note.json()["ref"]["annotation"]["rev"] == 1
    book = client.get(INBOX + f"/owner/notebook{q}").json()
    assert [(m["id"], m["annotation"]["text"], m["summary"]["subject"]) for m in book["memberships"]] == [
        (rid, "worker note", "Weekly metrics")]
    draft = client.post(INBOX + f"/owner/desktop/items/{iid}/ask-draft{q}",
                        json={"intent": "state", "profile": "worker", "content_digest": item["content_digest"]})
    assert draft.status_code == 200 and draft.json()["binding"]["item_id"] == iid
    key = harness.pair_device(world, package, "default", "phone-owner")
    assert client.post(INBOX + f"/owner/desktop/items/{iid}/notebook/keep{q}", headers={"X-Omnia-Device-Key": key},
                       json={"intent": "state", "content_digest": item["content_digest"],
                             "client_mutation_id": "d2"}).status_code == 403
    # Read-only owner state/policy: no owner mailbox mutations through the reader router.
    assert client.patch(INBOX + f"/owner/items/{iid}/state{q}", headers=INTENT,
                        json={"expected_revision": 1, "is_read": True}).status_code in (404, 405)
    # Revoking the grant closes every owner route.
    grant(world)
    for path in (f"/owner/items/{iid}", "/owner/items", "/owner/notebook", f"/owner/items/{iid}/notebook"):
        assert code(client.get(INBOX + path + q)) == "reader_profile_denied", path


def test_f9_owner_router_device_key_semantics(env):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    world.settings["default"]["accepts_legacy"] = False
    grant(world, "worker")
    worker_key = harness.pair_device(world, package, "worker", "phone-w")
    owner_key = harness.pair_device(world, package, "default", "phone-o")
    path = INBOX + f"/owner/items/{item['item_id']}?profile=worker"
    assert code(client.get(path)) == "device_not_paired"
    assert client.get(path, headers={"X-Omnia-Device-Key": worker_key}).status_code == 401  # wrong store
    ok = client.get(path, headers={"X-Omnia-Device-Key": owner_key})
    assert ok.status_code == 200
    # iOS path: owner-bound Inbox client on the owner profile; Inbox-scoped memberships.
    kept = client.post(INBOX + f"/items/{item['item_id']}/notebook", headers={**INTENT, "X-Omnia-Device-Key": owner_key},
                       json={"content_digest": item["content_digest"], "client_mutation_id": "ios-1"})
    assert kept.status_code == 200
    book = client.get(INBOX + "/notebook", headers={"X-Omnia-Device-Key": owner_key}).json()
    assert [m["id"] for m in book["memberships"]] == [kept.json()["ref"]["id"]]
    assert code(client.get(INBOX + "/notebook")) == "device_not_paired"
    # Notes-only caller (no key) gets no annotation/metadata for that membership.
    assert client.get(NOTES + "/report-refs").json()["refs"] == []
    assert client.get(NOTES + "/report-refs/summaries").json()["summaries"] == [
        {"id": kept.json()["ref"]["id"], "available": False, "code": "device_not_paired"}]


# ----------------------------------------------------- F10 search/skew --

def test_f10_per_store_search_status_and_server_side_filters(env):
    """Probe test_probe_typed_search_status_is_last_profile_wins flipped."""
    world, client, _notes, package = env
    owner = harness.send_report(world, package, body="kumquat owner")
    local = harness.send_report(world, package, profile="other", body="kumquat other")
    keep(client, owner, mutation="o")
    keep(client, local, profile="other", mutation="l")
    pid_default = client.get(INBOX + "/capabilities").json()["profile_id"]
    pid_other = client.get(INBOX + "/capabilities?profile=other").json()["profile_id"]
    res = client.get(NOTES + "/search?q=kumquat&types=true").json()
    stores = {s["inbox_profile_id"]: s for s in res["report_search"]["stores"]}
    assert res["report_search"]["status"] == "partial"
    assert stores[pid_default]["status"] == "ok"
    assert stores[pid_other] == {"inbox_profile_id": pid_other, "status": "unavailable",
                                 "code": "reference_out_of_scope"}
    # Server-side filters over the complete result set.
    folder = client.post(NOTES + "/folders", json={"name": "Ops"}).json()
    extra = harness.send_report(world, package, subject="Ops kumquat", body="kumquat ops")
    in_folder = keep(client, extra, mutation="f", folder=folder["id"]).json()["ref"]
    client.post(NOTES + "/notes", json={"html": "<div>kumquat personal</div>"})
    by_folder = client.get(NOTES + f"/search?q=kumquat&types=true&folder_id={folder['id']}").json()
    assert [r["id"] for r in by_folder["results"]] == [in_folder["id"]]
    by_source = client.get(NOTES + "/search?q=kumquat&types=true&source=nobody").json()
    assert [r for r in by_source["results"] if r["type"] == "report_ref"] == []
    assert [r for r in by_source["results"] if r["type"] == "note"] == []  # notes have no report source
    future = client.get(NOTES + "/search?q=kumquat&types=true&since=2999-01-01").json()
    assert [r for r in future["results"] if r["type"] == "report_ref"] == []
    bad = client.get(NOTES + "/search?q=kumquat&types=true&since=yesterday")
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "invalid_filter"
    # The bridge pages through the whole store, not one page.
    bridge = harness.inbox_module(package, "bridge")
    for n in range(5):
        harness.send_report(world, package, subject=f"Page {n}", body=f"pagefruit {n}", attachment=None)
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    token = set_hermes_home_override(world.default)
    try:
        scope = bridge.Scope(harness.inbox_module(package, "host").service(world.default), world.default, "dashboard")
        ids, complete = scope.search_ids("pagefruit", page_size=2)
    finally:
        reset_hermes_home_override(token)
    assert len(ids) == 5 and complete is True


def test_f10_hot_upgrade_skew_is_a_typed_error(env, monkeypatch):
    world, client, _notes, package = env
    item = harness.send_report(world, package)
    ref = keep(client, item).json()["ref"]
    # An older, already-imported package module lacking the new entry points.
    monkeypatch.setattr(sys.modules[package], "api", SimpleNamespace(), raising=False)
    skew = client.get(NOTES + f"/report-refs/{ref['id']}/report")
    assert skew.status_code == 503
    assert skew.json()["detail"] == {"code": "inbox_bridge_unavailable", "reason": "counterpart_incompatible"}
