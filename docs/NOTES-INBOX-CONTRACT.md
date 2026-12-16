# Omnia Notes + Inbox — backend contract v2.2 (for UI lanes)

Status: **v2.2 candidate**, 2026-11-26. v2.1 plus the additive finish-round changes
in §0.2. Not frozen until released.
Fixture names in the tables refer to examples captured from the real routes during
development; no fixtures ship in either repository.

Versions: Inbox store **schema 4**, `BRIDGE_API` **2**, Notes `REFS_API` **2**.
Clients gate on capability flags (§3); a v1 bridge/refs counterpart is refused as
`counterpart_incompatible`.

## 0. What changed from v1 (client-visible)

| Area | v1 | v2 |
|---|---|---|
| Schema | 3 (+ meta-key extension) | **4**: released v1.2.0 code refuses the store before any write (§10) |
| Cross-profile reading | owner's `allowed_sender_profiles` (default `*`) | owner's explicit **`notebook_reader_profiles`** (default: owner only); sender rights never grant reading (§2) |
| Notes memberships | listed/mutable by any Notes caller | every read/mutation needs Inbox admission of the report's store; others get typed `restricted` rows (§4) |
| Purge / release | failed release hid the ref; GET `/state` expired trash | failed release stays **visible** (`phase:"releasing"`, `pending:"release_hold"`); GET never mutates; expiry only in admitted POST reconcile; admitted Inbox delete completes pending releases (§4, §5) |
| Hold namespace | `hermes-notes` | `hermes-notes-<notes store id>`; legacy holds adopted by their own store only (§1) |
| Owner reports from routed profiles | not reachable from desktop Inbox page | **`/v1/owner/...`** reader router (§5.2) |
| Editions | every cron send enrolled | **opt-in** (owner policy or explicit `edition_slot`/`correction`); unenrolled cron sends behave as v1.2.0 (§9) |
| changes_only | timestamps blanked; subject/kind/tags ignored | content-exact: subject, kind, tags, attachments, body dates compared; only `Generated[ at/on]:` lines and `<!-- omnia-inbox:volatile -->` lines ignored; exceptions never suppressed (§9) |
| Run identity | `script_declared` shared series with `host_cron` | `run_id_source` is part of series and edition keys; `script_declared` documented unauthenticated (§9) |
| Suppressed editions | no receipt; reader re-imported; CLI printed body | signed suppression receipt + status line; reader skips (§9) |
| Typed search | one scalar status; client-side filtering | per-store status; server-side folder/source/job/date filters over all pages (§4) |
| `item_retained` | state + counts | + every hold (holder, placing profile) + memberships + `action` (§5) |

### 0.1 Fix round F2 delta (v2 → v2.1) — live client workers must apply

Versions unchanged (schema 4, `BRIDGE_API 2`, `REFS_API 2`); new capability flags
let clients detect v2.1.

| # | Change | Client action | Fixtures |
|---|---|---|---|
| D1 (N1) | **Purge requires `base_rev`** — the `rev` of the TRASHED membership — on every client purge route: Notes `DELETE /report-refs/{id}?base_rev=` when the ref is in Recently Deleted; Inbox `POST [/desktop]/items/{id}/notebook/{ref}/purge` and `/v1/owner[/desktop]/…/purge` body `{base_rev}`. Missing → **428 `base_rev_required`**; other rev → **409 `stale_revision`** (`current`=Ref); restored meanwhile → **409 `reference_not_trashed`** (`current`=Ref); non-int → 400 `invalid_base_rev`. Checked under the store lock together with the release: an acknowledged restore/keep/annotation can no longer be lost. A pending result now carries `rev`; retry a `phase:"releasing"` ref with that same `base_rev`. | Send `base_rev` = the `rev` from the trash/remove response (or the listed Ref). On 409 refresh the row. Gate on Notes `features.purge_base_rev`. | `notes.report_refs.purge`, `…purge.base_rev_required_428`, `…purge.stale_revision_409`, `…purge.pending_release`, `inbox.desktop_purge`, `inbox.desktop_purge.base_rev_required_428`, `inbox.owner.desktop_purge` |
| D2 (N3) | **Write authority.** The store owner may change every membership of its store. A profile admitted through the owner's reader grant (`/v1/owner/...`, or Notes `?profile=<routed>`) may READ all of them (annotations included) but move/pin, annotate, trash, restore, purge only memberships it placed: else **403 `membership_write_denied`** `current:{placed_by_profile, action:"ask_store_owner"}`. Keeping an item the owner already kept returns the owner's membership (`existing`) and never transfers it. `Ref` gains **`placed_by_profile`** (null for older records; then the Inbox hold's attribution decides, never the caller). `GET /v1/owner` gains `membership_writes:"all"\|"own_placed_only"`. A grantee's `POST /trash/empty` skips memberships it may not write. | Render memberships with `placed_by_profile` ≠ the active profile read-only when `membership_writes == "own_placed_only"`; handle 403 typed. Gate on `features.membership_write_authority`. | `inbox.owner.desktop_annotation.membership_write_denied_403`, `notes.report_refs.annotation.membership_write_denied_403`, `inbox.owner.desktop_keep`, `inbox.owner.desktop_annotation`, `inbox.owner.desktop_remove`, `inbox.owner.describe` |
| D3 (N4) | **Device keys are refused on Notes report routes**: any `X-Omnia-Device-Key` / `Authorization: OmniaDevice …` on a Notes report-ref/search/summaries/reconcile/recover route → **403 `device_key_not_accepted_on_notes`** `action:"use_inbox_namespace"`; list routes show such rows as `restricted` with that code. Personal-note routes ignore the header (no new credential). | iOS: never attach the Inbox key to the Notes client; use `GET /v1/notebook` and the Inbox membership routes (already the documented path). | `notes.report_refs.report.device_key_refused_403` (replaces `notes.report_refs.report.device_key`, which was 200), `inbox.notebook.listing.device_key` |
| D4 (N5) | **Folder delete** (`DELETE /folders/{id}`, subfolders included): memberships the caller may write go to Recently Deleted as before; all others only move to the built-in `notes` folder (never trashed; hold + annotation untouched; still restricted for that caller). Response gains **`report_refs_moved`**. | Show `report_refs_moved` when > 0 ("moved to Notes; you cannot remove them"). | `notes.folders.delete.unadmitted_moves_refs` |
| D5 (N2) | **Store identity fails closed when lost.** Missing `refs/.store-id.json` while records prove an identity existed → **503 `notes_store_identity_missing`** `current:{store_ids[], action:"restore_identity_file_or_recover_identity"}` on keep/purge/reconcile (reads keep working). A record from another store → 409 `reference_store_mismatch` (never held/released/purged here; reported by reconcile as `unresolved` with that code). New operator route **`POST /report-refs/recover-identity`** `{store_id, confirm}`. Records now carry `store_id`. | Show these as operator states (not retryable by the user). Do not call recover-identity automatically; it is an explicit operator action (§4, §10). Gate on `features.store_identity_recovery`. | `notes.report_refs.reconcile.identity_missing_503`, `notes.report_refs.recover_identity`, `…recover_identity.confirmation_required_400` |
| D6 (N6) | Envelope stamp needs the documented colon (`Generated[ at\|on]: <date[time]>`); `Generated 2026-…` is now content. Tag `error` is an exception like kind `error` (one vocabulary). `correction:false` alone no longer enrols a send (legacy id kept). Genuine bugs are no longer reported as `counterpart_incompatible` (skew is decided by entry-point checks at load). | Producers: write `Generated at: …`. No UI change. | `inbox.send_results.editions` |

### 0.2 Finish round delta (v2.1 → v2.2)

Versions unchanged (schema 4, `BRIDGE_API 2`, `REFS_API 2`). All changes are additive
or turn an untyped error into a typed one.

| # | Change | Client action |
|---|---|---|
| E1 | **Typed search covers archived kept reports.** `report_search.stores[].status == "ok"` means both the inbox and the archived views were searched. Notes `GET /health` → `features.search_archived: 1`; the Inbox bridge lists `"search_archived"`. Against an older Inbox the store row is `{status:"truncated", code:"archived_not_searched"}` and the overall status is `"partial"`. | Trust a Notes `ok` only when `features.search_archived >= 1`; otherwise tell the user the Inbox plugin is older and archived reports were not searched. |
| E2 | `PUT /report-refs/{id}/annotation` on a ref in Recently Deleted returns `rev` + 1 (live refs unchanged), so a purge holding the older `rev` gets 409 `stale_revision`. | Purge with the `rev` from the latest response. |
| E3 | `DELETE /report-refs/{id}?base_rev=x` with a non-integer `x` (any length) → **400 `invalid_base_rev`** (was a FastAPI 422 list). | Keep parsing both shapes for older servers. |
| E4 | `POST /report-refs/reconcile` from a routed reader → **403 `reconcile_requires_store_owner`**. A routed reader's keep that would finish an unattributed `pending_hold` membership → **403 `membership_write_denied`**; the owner's keep or reconcile finishes it under the owner. | Treat as typed 403s. |
| E5 | `POST /report-refs/recover-identity`: **409 `recovery_evidence_ambiguous`** `current:{store_ids, ref_counts, action}` when records carry more than one store id; **403 `identity_recovery_requires_store_owner`** when the caller's Inbox is not the store of those records. | Operator states only; never call automatically. |
| E6 | Folder delete and `POST /trash/empty` treat a membership whose attribution cannot be read as not writable (moved / skipped), never aborting midway. | None. |

**Known limit (v2.2).** `recover-identity` with `restore_original_identity` trusts the
operator's confirmation. Run it only on the store's own restored data while no other
copy of that store is live: if a store that has no identity and no records of its own
receives one record of another live store, recovery can adopt that store's id and a
later reconcile releases the other store's holds as orphans (§10).

## 1. Identity

| Concept | Value | Source |
|---|---|---|
| Canonical report reference | `{inbox_profile_id, item_id, content_digest}` | Inbox `capabilities.profile_id`, item `id`, item `content_digest` |
| Edition | one Inbox item; immutable body/attachments; `content_digest` pins its bytes | existing |
| Notebook membership | Notes record `r<32 hex>`; folder + annotation; no report text | Notes |
| Notes store identity | random `store_id` persisted in `<notes store>/refs/.store-id.json`, bound to the store's resolved path; also stamped into every membership record (`store_id`) so a lost identity file is detectable and recoverable | Notes |
| Retention hold | Inbox `(holder="hermes-notes-<store_id>", hold_id=<ref id>)` → item; `placed_by_profile` = request profile | Inbox |
| Series / run | `edition.series_id` (sender profile + run_id_source + job + slot), `edition.edition_key` (… + run) | Inbox |

Never use `generation`, local paths or `objects/<sha>` as identity. Report bodies
are **untrusted Markdown** (Inbox Markdown renderer; no raw HTML, no remote loads;
never render a report through Notes HTML).

## 2. Authorization model (both namespaces)

- Outer layer: Hermes dashboard auth + profile scope (`?profile=<name>`), unchanged.
- Inbox content and **membership metadata** (body, attachments, titles, summaries,
  search hits, annotations, folder of a kept report) are returned only after the
  **existing Inbox admission at the canonical target store**:
  - device key (`X-Omnia-Device-Key` or `Authorization: OmniaDevice <key>`) is verified
    against the **target profile's** Inbox pairing store; invalid keys never fall back;
  - without a key, the target's `accepts_legacy` and owner pins (`owner_user_id`/`owner_provider`) apply.
- Canonical target selection uses operator config only: the request profile's own
  store, or the owner store named by that profile's `owner_inbox_home`.
- **Reader grant (new).** A target other than the request profile must have
  `omnia-inbox` enabled (`owner_inbox_disabled`) and list the request profile in its
  own setting `plugins.entries.omnia-inbox.settings.notebook_reader_profiles`
  (list of profile names; default `[]` = owner only; no wildcard; invalid → 503
  `invalid_reader_grant`; not listed → 403 `reader_profile_denied`).
  `allowed_sender_profiles` only governs SENDING and never grants reading.
  Granting is an operator config change on the owner; nothing in this contract writes it.
- **Per-device grant semantics.** A device key is bound to exactly one
  (profile, Inbox pairing store). It admits only that store's reports and
  memberships: directly on that profile's routes, or via a routed profile's
  `/v1/owner/...` / Notes routes when that routed profile holds the owner's reader
  grant AND the key belongs to the OWNER's pairing store. A key paired on profile A
  never admits profile B. Desktop (`/desktop/...`) routes refuse device keys (403
  `desktop_route_not_for_devices`). There is no Notes device identity, and the Notes
  report routes **refuse** any Inbox device key (403 `device_key_not_accepted_on_notes`,
  `action:"use_inbox_namespace"`); a device reaches memberships only through the
  Inbox namespace (`/v1/notebook`, `/v1/items/{id}/notebook…`, `/v1/owner/...`) (§7).
- **Cross-add-on mutation grant model (v2.1).** Memberships are report-scoped metadata.
  (a) **Store owner** — an Inbox admission of the store as its own profile
  (dashboard, or that store's device key on the Inbox namespace): may keep, read,
  move/pin, annotate, move to Recently Deleted, restore and purge EVERY membership
  of that store's reports, including ones a reader grantee placed.
  (b) **Reader grantee** — a routed profile admitted through the owner's
  `notebook_reader_profiles`: may read every membership of the owner's store
  (annotations included, as shared report metadata) and keep reports, but may
  change only memberships whose `placed_by_profile` is itself (403
  `membership_write_denied` otherwise). **The reader grant never implies overwriting
  or purging memberships placed by the owner or by other profiles.** Attribution
  is the membership record's `placed_by_profile`, else the Inbox hold's
  `placed_by_profile` (recorded by the Inbox at keep time); a membership with no
  attribution is the owner's. A keep that returns an existing membership never
  changes its attribution. No new grant is added by this rule; it only narrows
  what the existing grant confers.
  (c) A Notes-only caller (dashboard session without Inbox admission for the
  report's store) cannot read or mutate any membership of that store: it sees typed
  `restricted` rows only.
  (d) Deleting a Notes folder (a Notes operation): memberships the caller may write
  (a/b) move to Recently Deleted (reversible, holds untouched); every other
  membership only moves to the built-in `notes` folder (never trashed, so trash
  expiry can never complete a deletion the caller had no right to). Permanent
  removal always needs admission, write authority and the exact `base_rev`.
- Hosted/isolated plugin mode: the bridge is **unsupported** (501
  `bridge_unsupported_in_isolated_host`). Live config uses in-process mode.
- New Notes mutation routes require `Content-Type: application/json` (415
  `json_required`) and refuse cross-origin `Origin`/`Sec-Fetch-Site` (403
  `cross_origin_denied`). Inbox phone routes need `X-Omnia-Inbox-Intent: state`;
  desktop routes carry `"intent":"state"` in the body.

## 3. Capability detection (clients MUST gate on these)

**Inbox `GET /v1/capabilities`** (fixtures `inbox.capabilities`, `inbox.capabilities.routed_not_granted`):
- `schema_version: 4`; `operations` += `"hold"`, `"editions"`
- `features`: `{retention_holds:1, editions:1, extensions:[…], edition_policies:[…], notification_delivery:"not_supported"}`
- `notebook`: `{status:"ready"|"unavailable", refs_api:2|null, code?}`
- `owner_routing`: `{bridge_api:2, source_profile_name, owner_configured, owner_profile_name, resolution_order[], reader_granted:bool, reader_code?}`
  or `{status:"unavailable", code}`. Use the `/v1/owner/...` router (§5.2); never hardcode `default`.
- `ask_draft`: `{staged_only:true, send:false}`

**Notes `GET /health`** (fixtures `notes.health`, `notes.health.routed_granted`, `notes.health.bridge_disabled`):
- `features`: `{report_refs:2, annotations:1, typed_search:1, ask_draft:1, reconcile:1, store_scoped_holds:1, search_filters:1, restricted_refs:1, purge_base_rev:1, membership_write_authority:1, store_identity_recovery:1, search_archived:1}` (`purge_base_rev`…`store_identity_recovery`: v2.1; `search_archived`: v2.2)
- `inbox_bridge`: `{status:"ready", bridge_api:2, features[], owner_profile_name, owner_configured, reader_granted}` or
  `{status:"unavailable", code:"counterpart_disabled"|"counterpart_missing"|"counterpart_incompatible"|"host_surface_unavailable"|…, bridge_api}`

Hide Keep/annotation/report rows when the relevant flag is absent.

## 4. Notes namespace routes (`/api/plugins/hermes-notes`)

Error envelope: `{"detail": {"code": "...", "current"?: ..., "reason"?: ...}}`.
"Admission" below = §2 Inbox admission for the store of the membership's report.
"Write authority" = §2 (a)/(b): 403 `membership_write_denied` for a reader grantee on
a membership it did not place. Any Inbox device key on these routes → 403
`device_key_not_accepted_on_notes` (lists: `restricted` rows with that code).

| Method & path | Body / query | Success | Errors |
|---|---|---|---|
| `GET /report-refs` | — | `{refs:[Ref] (admitted stores only), restricted:[{id, inbox_profile_id, code, status}], api:2}` | — |
| `GET /report-refs/summaries` | — | `{summaries:[{id, available:true, title, subject, summary, kind, tags, profile_name, sender_profile_name, accepted_at, completed_at, source_kind, job_id, job_name, state, attachment_count, retention, edition}], trust}`; unadmitted/unavailable: `{id, available:false, code}` | — |
| `POST /report-refs` | `{item_id, content_digest, client_mutation_id, folder_id?, inbox_profile_id?}` | `{ref, status:"created"\|"existing"\|"replayed", inbox:{inbox_profile_id, profile_name, auth}}` | 400 `unknown_field`/`invalid_item_id`/`invalid_content_digest`/`client_mutation_id_required`/`unknown_folder`; 404; 409 `content_digest_mismatch`/`mutation_key_conflict`/`notes_store_relocated`; 410 `item_deleted`; 503 `keep_pending_retry` (replay same `client_mutation_id`)/`notes_store_identity_corrupt`; §2/§8 errors |
| `GET /report-refs/{id}` | — | `Ref` | admission errors; 404 `reference_not_found` |
| `PUT /report-refs/{id}` | `{base_rev, folder_id?, pinned?}` | `Ref` | admission; write authority; 428 `base_rev_required`; 409 `stale_revision`/`reference_releasing`; 400 `unknown_folder` |
| `PUT /report-refs/{id}/annotation` | `{base_rev:<annotation.rev>, text}` (≤20,000 chars, no control chars except `\n\t`) | `Ref` (annotation.rev+1; `rev` unchanged on a live ref; v2.2: **`rev`+1 on a ref in Recently Deleted**, so a purge holding the older `rev` gets 409 `stale_revision`) | admission; write authority; 428; 409 `stale_annotation`/`reference_releasing`; 400 `invalid_annotation` |
| `DELETE /report-refs/{id}?base_rev=` | `base_rev` optional on a live ref; **required** on a trashed/releasing ref | live → `{ok, permanent:false, ref}` (Recently Deleted, hold kept). Trashed → `{ok, id, permanent:true, hold_released:true}` or `{…, hold_released:false, pending:"release_hold", rev}` (ref stays **visible**, `phase:"releasing"`; retry with the same `base_rev`) | admission (401/403/404/503); write authority; **428 `base_rev_required`**; v2.2: a non-integer `base_rev` is 400 `invalid_base_rev` (was FastAPI 422); 409 `stale_revision`/`reference_not_trashed`/`reference_store_mismatch`/`notes_store_relocated`; 400 `invalid_base_rev`; 503 `notes_store_identity_corrupt`/`notes_store_identity_missing` |
| `POST /report-refs/{id}/restore` | — | `Ref` (folder falls back to `notes`) | admission; write authority; 409 `reference_releasing` |
| `GET /report-refs/{id}/report` | — | `{ref, report, inbox, render:{format:"markdown", trust:"untrusted_report_body", html:false}}` | 404 `report_not_found`; 410 `report_deleted`; 409 `edition_mismatch`; admission |
| `GET /report-refs/{id}/attachments/{aid}` | — | `{id, filename, mime, size, sha256, data_base64, owner:"omnia-inbox"}` (≤20 MiB, bytes re-verified) | 413; 410; 503 `attachment_corrupt` |
| `POST /report-refs/{id}/ask-draft` | `{profile, content_digest, include_annotation?}` | AskDraft (§6) | 400 `invalid_target_profile`; 404 `target_profile_not_found`; 409 `edition_mismatch` |
| `POST /report-refs/reconcile` | `{inbox_profile_id?}` | `{inbox_profile_id, store_id, holder, activated, abandoned, released, expired, orphan_holds_released, holds_restored, legacy_holds_adopted, retained, unresolved:[{id, phase, code?}]}` (`code:"reference_store_mismatch"` for another store's record; `not_found`/`item_deleted` for dangling refs — reported, never auto-deleted). Stamps `store_id` on older records. | admission as the store OWNER (v2.2: routed reader → **403 `reconcile_requires_store_owner`**); 409 `notes_store_relocated`; 503 `notes_store_identity_corrupt`/`notes_store_identity_missing`; typed Inbox failure (e.g. 503 `hold_listing_incomplete`) → that code, nothing released |
| `POST /report-refs/recover-identity` (v2.1, **operator only**) | `{store_id, confirm}`; `confirm` = `"restore_original_identity"` (identity file missing) or `"original_store_retired"` (relocated copy becomes the store) | `{store_id, recovered:"missing"\|"relocated", refs_with_store_id, refs_other_store}`; then run reconcile | admission as the store OWNER (routed → 403 `identity_recovery_requires_store_owner`; v2.2: also 403 when the caller's own Inbox is not the store of a record carrying `store_id`); v2.2: identity missing and records carry several ids → **409 `recovery_evidence_ambiguous`** `current:{store_ids, ref_counts:{<id>:n}, action:"move_other_store_records_aside_or_restore_identity_file"}` (never adopts another store's id); 400 `invalid_store_id`/`recovery_confirmation_required` (`current:{confirm}`); 409 `notes_store_identity_present`/`recovery_evidence_missing` (`current:{store_ids}`: the id must be carried by this store's own records); 503 `notes_store_identity_corrupt` (restore the file from backup). Never moves or releases a hold. |
| `GET /search?q=` | (old) | `{ids}` unchanged (note ids) | — |
| `GET /search?q=&types=true[&folder_id=&source=&job=&since=&until=]` | `since`/`until`: ISO date or datetime (or epoch ns) | `{ids, results:[{type:"note", id} \| {type:"report_ref", id, ref, matched:["report"\|"annotation"]}], report_search:{status:"ok"\|"partial"\|"unavailable"\|"not_needed", stores:[{inbox_profile_id, status:"ok"\|"truncated"\|"unavailable", code?}], code?}, report_matches}`. v2.2: report hits include **archived** kept reports; a store is `ok` only when both the inbox and archived views were searched completely; an Inbox without bridge feature `search_archived` gives `status:"truncated", code:"archived_not_searched"` | 400 `invalid_filter` |
| `GET /state` | (old) | old keys + `report_refs:[Ref]` (admitted) + `report_refs_restricted:[…]`; **no side effects on memberships** | — |
| `DELETE /folders/{id}` | (old) | old keys + `report_refs_trashed` (memberships the caller may write, now in Recently Deleted) + `report_refs_moved` (v2.1: all others, moved to `notes` only) | — |
| `POST /trash/empty` | (old) | old keys + `report_refs_removed`, `report_refs_pending_release`, `report_refs_skipped:[{inbox_profile_id, code}]` (unadmitted stores untouched; a grantee's memberships-it-may-not-write untouched) | — |

`Ref` = `{id, kind:"inbox_report", folder_id, ref:{inbox_profile_id,item_id,content_digest}, pinned, created_at, updated_at, deleted_at, rev, phase:"active"|"pending_hold"|"releasing", pending:null|"release_hold", annotation:{text, rev, updated_at}, placed_by_profile:string|null}` (epoch seconds, float; `placed_by_profile` v2.1).
Show `phase:"releasing"` rows in Recently Deleted as "removal pending"; a repeated
DELETE **with the same `base_rev`** retries the release. Trash expiry (30 days, as for notes) is applied by the
admitted `POST /report-refs/reconcile`, never by GET.

Search semantics: every filter is applied on the server over every page of each
admitted store (bounded at 2,000 report ids per store, reported as `truncated`).
`folder_id` filters notes and refs; `source` = report sender profile and `job` are
report-only (notes are excluded when present); `since`/`until` apply to note
`updated_at` and report delivery time. Annotation and report matches are only ever
returned for admitted stores. No snippets.

## 5. Inbox namespace routes (`/api/plugins/omnia-inbox/v1`)

### 5.1 Own-profile routes (unchanged paths; compatible)

| Method & path | Body | Success | Errors |
|---|---|---|---|
| `GET /items/{id}` | (old) | old keys + `retention:{held, hold_count, holders[], placed_by_profiles[]}` + `edition` | old |
| `DELETE /items/{id}`, `POST /desktop/items/{id}/delete` | (old) | old (`+ pending_releases_completed` when the delete first completed pending membership releases) | **409 `item_retained`**, `current:{is_read, archived, revision, retention:{…, holds:[{holder, hold_id, item_id, content_digest, created_at, placed_by_profile}]}, memberships:[Ref]\|null, notes:{status, code?}, action:"remove_from_notebook", pending_releases_completed}` |
| `GET /notebook` | — | `{inbox_profile_id, memberships:[Ref + {available, code?, summary:{title, subject, summary, kind, tags, …, sender_profile_name, state, attachment_count, edition}}], notes:{status}, trust}` — Inbox-scoped membership listing through Inbox admission | old admission errors |
| `GET /items/{id}/notebook` | — | `{item_id, content_digest, inbox_profile_id, retention, memberships:[Ref] (live, Recently Deleted and pending), notes}` | old item errors |
| `POST /items/{id}/notebook` / `POST /desktop/items/{id}/notebook/keep` | `{content_digest, client_mutation_id, folder_id?}` | as Notes keep | `notes_bridge_unavailable` (reason) + Notes keep errors |
| `DELETE /items/{id}/notebook/{ref}` / `POST /desktop/items/{id}/notebook/{ref}/remove` | `{base_rev?}` | `{ref, trashed, permanent:false}` | 404 `reference_not_found`; 409; 403 `membership_write_denied` (owner router only) |
| `POST [/desktop]/items/{id}/notebook/{ref}/restore` | `{}` | `{ref}` | 404; 409 `reference_releasing`; 403 `membership_write_denied` (owner router only) |
| `POST [/desktop]/items/{id}/notebook/{ref}/purge` | **`{base_rev}`** (v2.1, required: the trashed membership's `rev`) | as Notes purge | 409 `reference_not_trashed`/`stale_revision`/`reference_store_mismatch`; **428 `base_rev_required`**; 400 `invalid_base_rev`; 403 `membership_write_denied` (owner router only); 503 `notes_store_identity_missing` |
| `PATCH /items/{id}/notebook/{ref}/annotation` / `POST /desktop/…/annotation` | `{base_rev, text}` (64 KiB JSON cap) | `{ref}` | 409 `stale_annotation`; 400 `invalid_annotation`; 403 `membership_write_denied` (owner router only) |
| `POST [/desktop]/items/{id}/ask-draft` | `{profile, content_digest}` | AskDraft | as Notes |
| `GET /editions?job_id=&profile_name=&limit=` (1–200) | — | `{editions:[Edition], has_more}` newest first, incl. suppressed | 400 `invalid_page` |
| `GET /editions/policies`; `PUT /editions/policies` (header intent) / `POST /desktop/editions/policies` (body intent) | `{profile_name, job_id, delivery, notify?, expected_revision}` (0 to create) | as v1 | 400 `invalid_delivery_policy`/…; 409 `revision_conflict` |

### 5.2 Owner-routed reader router `/v1/owner/...` (new; F9)

Resolves the operator-configured owner of the request profile (or the profile's
own store when none is configured) through the bridge: owner enabled → owner's
reader grant for the request profile → owner's own admission. A fixed set of
concrete routes (not a proxy). **Owner mailbox state (read/archive/delete/tags) and
policies are not mutable here.** Desktop variants refuse device keys.

| Method & path | Notes |
|---|---|
| `GET /owner` | `{owner:{inbox_profile_id, profile_name, auth}, source_profile_name, owner_configured, reader_granted, operations[], mailbox_state_mutations:false, membership_writes:"all"\|"own_placed_only"}` (`membership_writes` v2.1: `own_placed_only` whenever the owner is another profile) |
| `GET /owner/items` | same query/shape as `/items` (search: `q`, `tag`, `sender`, `job`, `kind`, `since`, `until`, cursors) without `reader_scan` |
| `GET /owner/items/{id}` | detail (+ retention, edition) |
| `GET /owner/items/{id}/attachments/{aid}` | JSON base64 `{id, filename, mime, size, sha256, data_base64, owner}` ≤20 MiB, sha256 re-verified |
| `GET /owner/unread-count`, `GET /owner/editions`, `GET /owner/editions/policies` | read only |
| `GET /owner/notebook`, `GET /owner/items/{id}/notebook` | as §5.1 for the owner store |
| `POST /owner/items/{id}/notebook` · `POST /owner/desktop/items/{id}/notebook/keep` | keep |
| `DELETE /owner/items/{id}/notebook/{ref}` · `POST /owner/desktop/items/{id}/notebook/{ref}/remove` | to Recently Deleted |
| `POST /owner[/desktop]/items/{id}/notebook/{ref}/restore` · `…/purge` | restore / permanent removal (`{base_rev}` required for purge) — own memberships only for a routed profile |
| `PATCH /owner/items/{id}/notebook/{ref}/annotation` · `POST /owner/desktop/items/{id}/notebook/{ref}/annotation` | annotation — own memberships only for a routed profile |
| `POST /owner/items/{id}/ask-draft` · `POST /owner/desktop/items/{id}/ask-draft` | stage-only draft |

Errors: 403 `reader_profile_denied`/`owner_inbox_disabled`/`membership_write_denied`, 401 `device_not_paired`
(top-level `{code}` as elsewhere in the Inbox namespace), 403 `owner_identity_not_authorized`,
503 `invalid_reader_grant`/`owner_inbox_unavailable`/`counterpart_incompatible`, item errors.

There is intentionally **no raw hold route**; holds are created/released only by the
membership protocol.

## 6. Ask-about-this draft (stage only) — unchanged

`{staged_only:true, send:false, target:{profile, exists_on_host:true, availability:"verify_with_client_roster"}, binding:{inbox_profile_id, item_id, content_digest}, draft, truncated, context_scope:"this_report_edition_only"}`.
The client picks the profile from its actual roster (missing/offline → show it; never
fall back). Body quoted, ≤40,000 chars with a visible truncation line; annotation only
with `include_annotation:true` (Notes route). Desktop: `host.newChat(profile)` +
`host.composer.setDraft('new', draft)`; iOS: `HermesSessionChat(target:.new(profile:))`
+ draft store. Never auto-send.

## 7. Client paths

- **Desktop Notes page** (namespace `hermes-notes`, active profile): memberships,
  report rows and reading through Notes routes. Purge from Recently Deleted sends the
  row's `rev` as `base_rev`; rows with `placed_by_profile` ≠ the active profile are
  read-only for a routed profile (403 `membership_write_denied`). Rows it cannot read appear in
  `restricted` with a typed code (e.g. `device_not_paired` against an
  `accepts_legacy:false` owner, `reader_profile_denied` for an ungranted routed
  profile) — show them as "needs Inbox access", never hide them. Desktop cannot read
  reports at all from an `accepts_legacy:false` owner (no device key on desktop).
- **Desktop Inbox page** (namespace `omnia-inbox`, active profile): own store on the
  existing routes; owner reports, owner notebook memberships, keep/annotate/remove and
  ask via `/v1/owner/...` (desktop variants) when `owner_routing.owner_configured`
  and `reader_granted`. Handle 409 `item_retained` by showing `current.memberships`
  and `current.retention.holds` with `action`.
- **iOS**: an Inbox client bound to `(server, owner profile, omnia-inbox)` with the
  key paired on the OWNER's Inbox. Report content, attachments, `GET /v1/notebook`
  (memberships + summaries for Notes report rows) and membership operations all go
  through that Inbox client. The Notes client (no device identity) is used for
  personal notes/folders only; it must never carry an Inbox key (the Notes report
  routes refuse it: 403 `device_key_not_accepted_on_notes`). Against a
  device-only owner, Notes `GET /report-refs` returns those memberships as
  `restricted`; join metadata from the Inbox `GET /v1/notebook` instead.

## 8. Bridge availability and admission errors

| Code | HTTP | Meaning |
|---|---|---|
| `inbox_bridge_unavailable` + `reason` | 404/503 | Notes cannot load the Inbox bridge: `counterpart_disabled`, `counterpart_missing` (404), `counterpart_incompatible` (503: API version, or a missing entry point = hot-upgrade skew; decided by entry-point checks, never by catching errors raised inside the counterpart), `host_surface_unavailable` (503) |
| `notes_bridge_unavailable` + `reason` | 404/503 | Inbox cannot load the Notes membership store (same reasons) |
| `reader_profile_denied` / `invalid_reader_grant` | 403 / 503 | owner has not granted this profile reading / invalid grant config |
| `notes_store_relocated` | 409 | Notes store identity bound to another path (copy/restore elsewhere); hold mutations refused |
| `notes_store_identity_corrupt` | 503 | unreadable store identity; hold mutations refused |
| `notes_store_identity_missing` | 503 | v2.1: identity file missing while records prove one existed; `current.store_ids`; hold mutations refused until the file is restored or `recover-identity` is run (operator) |
| `reference_store_mismatch` | 409 | v2.1: the record belongs to another Notes store (partial restore/merge); never held, released or purged here |
| `membership_write_denied` | 403 | v2.1: reader grantee changing a membership it did not place; `current:{placed_by_profile, action}` |
| `membership_attribution_unavailable` | 503 | v2.1: attribution of an older record could not be read from the Inbox; nothing changed |
| `device_key_not_accepted_on_notes` | 403 | v2.1: Inbox device key sent to a Notes report route; `action:"use_inbox_namespace"` |
| `base_rev_required` / `stale_revision` / `reference_not_trashed` | 428 / 409 / 409 | v2.1 purge fence (D1) |
| `inbox_admission_required` | 403 | purge attempted without an admitted Inbox scope |
| others | | `inbox_disabled_for_profile` 404, `reference_out_of_scope` 403, `invalid_owner_inbox_home`/`owner_inbox_unavailable` 503, `owner_inbox_disabled` 403, `device_not_paired` 401, `owner_identity_not_authorized` 403, `bridge_unsupported_in_isolated_host` 501 |

## 9. Scheduled editions (T3)

Producer: `inbox_send` tool / `hermes omnia-inbox send` CLI. Optional arguments:
tool `edition_slot` (`^[a-z0-9][a-z0-9_-]{0,63}$`), `correction` (bool); CLI
`--edition-slot`, `--correction`.

- **Opt-in.** A cron send (host or script run identity) becomes an edition only when
  the owner configured a policy for (sender profile, job) **or** the send passes
  `edition_slot` or `correction:true` (`correction:false` — the default — enrols
  nothing and keeps the legacy execution id). Otherwise it is a legacy send: byte-identical
  v1.2.0 execution ids, no `edition`, and several distinct reports per run are each
  delivered (fixture `legacy_multi_report_*`).
- **Run identity.** `host_cron` = `ctx.current_cron_execution()` (bound by the
  scheduler, authenticated; agent jobs). `script_declared` = CLI `--cron-job-id` +
  `--request-id`, **caller-declared and NOT authenticated** (any process with a
  shell in the profile can choose it; `edition.run_id_authenticated:false`).
  `run_id_source` is part of the series and edition keys, so the two never share a
  changes-only baseline and a correction never crosses sources. A
  scheduler-provided run token for no-agent jobs is a core follow-up.
- Key = (owner store, sender profile, run_id_source, job_id, run_id, slot). Same
  published content → `{status:"accepted", reason:"duplicate", item_id}` from any
  session (scratch attachments may be gone; saved manifest reused).
- Different content, same key → `{status:"failed", error:"edition_conflict",
  action:"use_edition_slot_or_correction", current:{item_id, revision, outcome, slot}}`.
  `correction:true` → NEW item, `revision+1`, `corrects=<previous delivered item or null>`,
  `corrects_edition:{edition_key, revision, outcome, item_id, delivered}` (links
  through suppressed editions). A correction with no earlier edition of that run →
  `{status:"failed", error:"correction_target_not_found", action:"send_without_correction"}`.
- Policies (per sender profile + job; default `every_run`): outcomes `delivered` |
  `first_run` | `changed` | `no_change`* | `delivered_comparison_unavailable` |
  `exception` | `repeat_exception`* | `recovery` | `no_exception`* | `correction`
  (*suppressed). `changes_only` compares subject, kind, tags, attachment
  names+sha256 and the body (NFC, LF, trailing spaces and blank runs normalized;
  receipt markers, whole `Generated[ at|on]: <date[time]>` lines — colon required
  directly after the label, so `Generated 2026-12-01` is content — and lines
  containing `<!-- omnia-inbox:volatile -->` ignored; every other date/time is
  content) against the last delivered edition of the series. An
  exception-classified report (`kind` or any tag in {exception, alert, failure,
  error}, case/space-insensitive; one vocabulary since v2.1) is never suppressed by
  `changes_only`. No previous /
  deleted previous / failed comparison → deliver. `exceptions_only`: identical
  repeated exception suppressed; first non-exception after an exception → `recovery`.
- **Suppressed result**: `{status:"suppressed", item_id:null, reason, edition,
  cron_output_text, cron_receipt_marker}`. A cron run (tool or `--cron-output`) prints
  `cron_output_text` (e.g. `Omnia Inbox: scheduled edition suppressed by policy
  (no_change); nothing delivered (job …, revision 1).`) followed by the marker —
  never the body. The archive reader verifies the signed suppression receipt
  against the edition row and skips the run (one archive per receipt; reuse → 409
  `cron_receipt_reused`). Delivered-item receipts are unchanged.
- `Edition` = `{series_id, edition_key, revision, job_id, run_id, run_id_source,
  run_id_authenticated, slot, sender_profile_name, scheduled_instant, started_at,
  run_source, item_id, delivered, outcome, exception, corrects, corrects_edition,
  policy:{delivery, notify}, notification:{preference, outcome:"not_supported"},
  created_at}` (fixture `inbox.send_results.editions`).
- **Notification**: preference stored/echoed only; outcome always `not_supported`.
  Do not show "notified".

## 10. Compatibility, migration and rollback

- **Schema 4 migration** runs once, in place, inside the existing write transaction:
  creates holds/editions/policies/suppression_receipts (idempotent for stores that
  ran the v1 meta-key extension), adds `holds.placed_by_profile`. Immutable report
  rows, digests, state and change sequence are untouched.
- **Downgrade fence.** Released v1.2.0 (schema 3) code opens a v4 store only to fail
  with `schema_too_new` before any write (proved by running the real `8cd1f6f` code:
  delete, maintenance and capture all refuse; table contents unchanged).
- **Rollback = restore the pre-upgrade backup** of `<home>/omnia-inbox/` (with the
  service stopped; do not keep `-wal`/`-shm` files from the newer database), plus the
  Notes store backup taken at the same time. Holds/memberships created after the
  backup are lost by design; never run older code over a v4 store.
- **Every Inbox copy that can open the owner store must upgrade together**,
  including any other profile's Inbox (e.g. a v1.2.0 copy in another profile that
  sends to the owner via `owner_inbox_home`): v1.2.0 sends to a v4 owner fail closed
  (`schema_too_new`) until that copy is upgraded. Notes needs `REFS_API 2` with
  `BRIDGE_API 2`; mismatches report `counterpart_incompatible`.
- Inbox detail/list/changes keys unchanged; detail adds `retention`/`edition`.
- Notes `/search` without `types` returns exactly `{ids}`; `/state`, `/health` only gain keys.
- Report refs live in `refs/` (plus `refs/.store-id.json`), invisible to old Notes
  clients, note search and the orphan-attachment sweeper. **Back up the Notes store
  WITH dotfiles** (`refs/.store-id.json`). Restore outcomes (drill on synthetic
  cloned data, `logs/fix2/drill-record.json`):
  - restore that skipped dotfiles → 503 `notes_store_identity_missing` naming the
    id; operator runs `recover-identity` (`restore_original_identity`) → full
    function; memberships created after the backup are lost and their holds released
    as orphans after the 1-hour grace;
  - store copied/moved to another path → 409 `notes_store_relocated`; operator
    either restores the original path or runs `recover-identity`
    (`original_store_retired`) — never run both copies;
  - never run `recover-identity` (`restore_original_identity`) on a partial copy
    while the original store is still live: one copied record is enough evidence for
    recovery to adopt the original's id and later release its holds as orphans;
  - Inbox restored to an older backup than Notes → memberships of reports missing
    there are reported `unresolved` (`not_found`), never auto-deleted; operator
    removes them (trash + purge with `base_rev`) or restores a newer Inbox backup;
  - Notes store lost with no backup applied → a fresh store gets a new identity; the
    old holds keep their reports retained (`item_retained`, holder named) and **only
    restoring the Notes backup** releases them (no raw hold API by design).
- Legacy (unenrolled) sends keep byte-identical `execution_id`s.
- **Behaviour change kept:** desktop/phone Inbox delete of a kept item returns 409
  `item_retained`; the existing desktop UI shows it as a generic failure until the
  desktop lane handles `current.memberships`/`action`.
