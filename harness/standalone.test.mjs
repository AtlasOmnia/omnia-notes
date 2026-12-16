// Standalone lane: a notebook used without Omnia Inbox. Actual plugin.js + real React/React
// Query/jsdom; only the SDK, REST, storage and confirm() are synthetic boundaries. No live
// data, no network, no installs.
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'

const req = createRequire(`${process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'}/`)
const dep = (n) => JSON.stringify(pathToFileURL(req.resolve(n)).href)
const { JSDOM } = req('jsdom')
const dom = new JSDOM('<!doctype html><html><head></head><body><div id="root"></div></body></html>', { url: 'http://synthetic.local/', pretendToBeVisual: true })
for (const key of ['window', 'document', 'navigator', 'HTMLElement', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'getComputedStyle', 'DOMParser', 'localStorage', 'sessionStorage', 'requestAnimationFrame', 'cancelAnimationFrame']) {
  Object.defineProperty(globalThis, key, { value: dom.window[key], configurable: true, writable: true })
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true
const React = req('react'), client = req('react-dom/client'), rq = req('@tanstack/react-query')

const DIGEST = 'b'.repeat(64)
const IPC = (status, detail) => new Error(`Error invoking remote method 'hermes:api': Error: ${status}: ${JSON.stringify({ detail })}`)
const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'hn-standalone-lane-'))
process.on('exit', () => fs.rmSync(dir, { recursive: true, force: true }))
const sdkFile = path.join(dir, 'sdk.mjs')
fs.writeFileSync(sdkFile, `
  import { jsx } from ${dep('react/jsx-runtime')}
  import rq from ${dep('@tanstack/react-query')}
  export const useQuery = rq.useQuery, useQueryClient = rq.useQueryClient
  export const ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'nav', PALETTE_AREA = 'palette'
  const W = () => globalThis.__W
  export const host = {
    navigate: () => {}, notify: (n) => W().notices.push(n),
    state: { profile: { get: () => W().activeProfile, listen: () => () => {} } }
  }
  export function Button({ children, onClick, disabled, variant, title }) { return jsx('button', { type: 'button', onClick, disabled, title, 'data-variant': variant, children }) }
  export function Codicon({ name }) { return jsx('i', { 'data-icon': name }) }
  export function GlyphSpinner() { return jsx('span', { children: '…' }) }
  export function ErrorState({ title, description }) { return jsx('div', { role: 'alert', children: [title, ' ', description] }) }
`)
const src = fs.readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
const pluginFile = path.join(dir, 'plugin.mjs')
fs.writeFileSync(pluginFile, src
  .replace("from '@hermes/plugin-sdk'", `from ${JSON.stringify(pathToFileURL(sdkFile).href)}`)
  .replace("from 'react/jsx-runtime'", `from ${dep('react/jsx-runtime')}`)
  .replace("from 'react'", `from ${dep('react')}`))
let generation = 0
const freshPlugin = () => import(`${pathToFileURL(pluginFile).href}?t=${++generation}`)

// The backend's real /health shape (dashboard/plugin_api.py FEATURES + inbox_link.status()).
const FEATURES = { report_refs: 2, annotations: 1, typed_search: 1, ask_draft: 1, reconcile: 1, store_scoped_holds: 1, search_filters: 1, restricted_refs: 1, purge_base_rev: 1, membership_write_authority: 1, store_identity_recovery: 1, search_archived: 1 }
const NO_INBOX = { status: 'unavailable', code: 'host_surface_unavailable', bridge_api: null }
const ref = (over = {}) => ({ id: 'r1', kind: 'inbox_report', folder_id: 'notes', ref: { inbox_profile_id: 'p1', item_id: 'i1', content_digest: DIGEST }, pinned: false, created_at: 1, updated_at: 1, deleted_at: null, rev: 1, phase: 'active', pending: null, annotation: { text: '', rev: 0 }, ...over })

function world(opts = {}) {
  const W = {
    activeProfile: 'default', calls: [], notices: [], store: new Map(),
    health: { ok: true, version: '0.2.3', features: FEATURES, inbox_bridge: NO_INBOX },
    folders: [{ id: 'notes', name: 'Notes', builtin: true }], notes: [], refs: [], restricted: [],
    ...opts
  }
  let seq = 0
  W.rest = async (p0, o = {}) => {
    W.calls.push({ path: p0, opts: JSON.parse(JSON.stringify(o)) })
    const url = new URL(p0, 'http://x'), p = url.pathname, method = o.method || 'GET'
    let m
    if (p === '/health') return W.health
    if (p === '/state') return { folders: W.folders, notes: W.notes.map((n) => ({ ...n, html: undefined })), smart_folders: [], lock_configured: false, report_refs: W.refs.map((r) => ({ ...r })), report_refs_restricted: W.restricted }
    if (p === '/report-refs/summaries') return { summaries: W.refs.map((r) => ({ id: r.id, available: false, code: W.health.inbox_bridge.code })) }
    if ((m = p.match(/^\/report-refs\/(\w+)\/report$/))) throw IPC(503, { code: 'inbox_bridge_unavailable', reason: W.health.inbox_bridge.code })
    if (p === '/attachments') return { attachments: [] }
    if (p === '/search') {
      const needle = url.searchParams.get('q').toLowerCase()
      const ids = W.notes.filter((n) => !n.deleted_at && `${n.title} ${n.html}`.toLowerCase().includes(needle)).map((n) => n.id)
      return { ids, results: ids.map((id) => ({ type: 'note', id })), report_search: { status: 'unavailable', code: W.health.inbox_bridge.code, stores: [] } }
    }
    if (p === '/notes' && method === 'POST') {
      const t = Date.now() / 1000
      const note = { id: `n${++seq}`, folder_id: o.body.folder_id || 'notes', html: o.body.html || '', title: 'New Note', snippet: '', tags: [], created_at: t, updated_at: t, rev: 1, attachments: 0, pinned: false, deleted_at: null }
      W.notes.push(note)
      return { ...note }
    }
    if ((m = p.match(/^\/notes\/(\w+)$/))) {
      const n = W.notes.find((x) => x.id === m[1])
      if (n && method === 'GET') return { ...n }
      if (n && method === 'PUT') { Object.assign(n, o.body, { rev: n.rev + 1 }); if (o.body.html) n.title = o.body.html.replace(/<[^>]+>/g, ' ').trim().split(/\s+/).slice(0, 4).join(' '); return { ...n } }
    }
    throw IPC(404, `unexpected ${method} ${p0}`)
  }
  return W
}

const settle = (ms = 30) => React.act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
const btn = (label) => qa('button').find((b) => b.textContent.trim() === label || b.getAttribute('aria-label') === label || b.title === label)
const reportsLink = () => qa('.hn-folder').find((f) => /^Reports/.test(f.textContent))
const kindOptions = () => qa('option, button').map((e) => e.textContent.trim())
const reportCalls = (W) => W.calls.filter((c) => /^\/report-refs/.test(c.path))
async function press(el) { assert.ok(el, 'element present'); await React.act(async () => { el.click() }); await settle() }

const clients = [], roots = []
async function mount(W) {
  const mod = await freshPlugin()
  globalThis.__W = W
  window.confirm = () => true
  localStorage.clear(); sessionStorage.clear()
  const regs = []
  mod.default.register({ register: (r) => regs.push(r), rest: W.rest, storage: { get: (k, d) => (W.store.has(k) ? W.store.get(k) : d), set: (k, v) => W.store.set(k, v) } })
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false, refetchOnWindowFocus: false, gcTime: Infinity } } })
  clients.push(qc)
  document.body.innerHTML = '<div id="root"></div>'
  const root = client.createRoot(document.getElementById('root'))
  roots.push(root)
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, regs.find((r) => r.id === 'route').render())) })
  await settle(80)
  return { mod, qc }
}
async function search(text) {
  const input = q('input.hn-search')
  assert.ok(input, 'search field present')
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, text)
    input.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
  await settle(350); await settle(80)
}
test.afterEach(async () => {
  while (roots.length) { const r = roots.pop(); try { await React.act(async () => r.unmount()) } catch { /* gone */ } }
  while (clients.length) clients.pop().clear()
})

test('stale Reports selection returns to All Notes when there is no Inbox or report', async () => {
  const W = world(); W.store.set('folder','__reports__')
  await mount(W)
  assert.equal(q('.hn-list-name').textContent, 'All Notes')
})

for (const code of ['host_surface_unavailable', 'counterpart_missing', 'counterpart_disabled']) {
  test(`empty new notebook without Inbox (${code}) shows no Reports controls or bridge warnings`, async () => {
    const W = world({ health: { ok: true, version: '0.2.3', features: FEATURES, inbox_bridge: { status: 'unavailable', code, bridge_api: null } } })
    await mount(W)
    assert.ok(q('.hn-sidebar, .hn-folder'), 'notebook rendered')
    assert.ok(!reportsLink(), 'no Reports sidebar link')
    assert.ok(!q('.hn-search-status'), 'no bridge warning')
    assert.ok(!kindOptions().includes('Reports'), 'no Reports kind filter')
    assert.doesNotMatch(document.body.textContent, /Inbox|kept report/i, 'nothing mentions an Inbox that is not installed')
    await search('anything')
    assert.ok(!q('.hn-search-status'), 'search adds no report-search warning')
    assert.ok(!q('[aria-label="Report sender filter"]'), 'no report sender filter')
    assert.doesNotMatch(document.body.textContent, /Inbox|kept report/i)
    assert.deepEqual(reportCalls(W), [], 'no report routes are called')
  })
}

test('without Inbox every ordinary note action still works: create, open, search', async () => {
  const W = world()
  await mount(W)
  await press(btn('New Note') || btn('New note'))
  const posts = W.calls.filter((c) => c.path === '/notes' && c.opts.method === 'POST')
  assert.equal(posts.length, 1, 'one note created')
  assert.equal(posts[0].opts.body.folder_id, 'notes')
  assert.ok(q('[contenteditable="true"]'), 'editor open for the new note')
  W.notes[0].html = '<div>Garden plan</div><div>tomatoes</div>'; W.notes[0].title = 'Garden plan'
  W.notes.push({ id: 'n9', folder_id: 'notes', html: '<div>Taxes</div>', title: 'Taxes', snippet: '', tags: [], created_at: 2, updated_at: 2, rev: 1, attachments: 0, pinned: false, deleted_at: null })
  await React.act(async () => { await clients.at(-1).invalidateQueries() }); await settle(60)
  await search('tomatoes')
  const titles = qa('.hn-row-title').map((t) => t.textContent.trim())
  assert.deepEqual(titles, ['Garden plan'], 'search finds the personal note only')
  assert.ok(!q('.hn-search-status'), 'no report-search warning')
  assert.deepEqual(reportCalls(W), [])
  assert.equal(W.notices.filter((n) => n.kind === 'error').length, 0, JSON.stringify(W.notices))
})

test('existing kept reports stay reachable with diagnostics during an Inbox outage', async () => {
  const W = world({ refs: [ref()] })
  await mount(W)
  assert.ok(reportsLink(), 'Reports link kept when the notebook holds report references')
  assert.match(q('.hn-search-status').textContent, /Kept reports can’t be opened right now: this Hermes version cannot connect Notes and Inbox/)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  assert.match(q('.hn-report-error').textContent, /cannot connect Notes and Inbox/, 'opening explains the outage')
  await press(reportsLink())
  assert.ok(q('.hn-row-report[data-ref-id="r1"]'), 'the Reports view lists the kept report')
})

test('a trashed kept report alone still keeps Reports access and diagnostics', async () => {
  const W = world({ refs: [ref({ deleted_at: 5 })] })
  await mount(W)
  assert.ok(reportsLink(), 'Reports link kept')
  await press(qa('.hn-folder').find((f) => f.textContent.includes('Recently Deleted')))
  assert.ok(q('.hn-row-report[data-ref-id="r1"]'), 'trashed kept report still listed for restore or removal')
})

test('restricted report references alone keep access and the Needs Inbox access section', async () => {
  const W = world({ restricted: [{ id: 'rX', inbox_profile_id: 'p2', code: 'reader_profile_denied', status: 403 }] })
  await mount(W)
  assert.ok(reportsLink(), 'Reports link kept')
  assert.match(document.body.textContent, /Needs Inbox access/)
  assert.ok(q('.hn-row-restricted[data-ref-id="rX"]'))
})

test('a ready Inbox with no kept reports keeps the Reports controls (unchanged behavior)', async () => {
  const W = world({ health: { ok: true, version: '0.2.3', features: FEATURES, inbox_bridge: { status: 'ready', bridge_api: 2, owner_configured: true } } })
  await mount(W)
  assert.ok(reportsLink(), 'Reports link shown when the Inbox is connected')
  assert.ok(!q('.hn-search-status'), 'no warning when ready')
})

test('reportsVisible gate: pure capability + membership rule', async () => {
  const { reportsVisible, reportFeatures } = await freshPlugin()
  assert.equal(typeof reportsVisible, 'function')
  const off = reportFeatures({ features: FEATURES, inbox_bridge: NO_INBOX })
  const on = reportFeatures({ features: FEATURES, inbox_bridge: { status: 'ready' } })
  assert.equal(reportsVisible(off, [], []), false)
  assert.equal(reportsVisible(off, [ref()], []), true)
  assert.equal(reportsVisible(off, [], [{ id: 'rX' }]), true)
  assert.equal(reportsVisible(on, [], []), true)
  assert.equal(reportsVisible(reportFeatures({ features: {} }), [ref()], []), false, 'old backend: never')
  assert.equal(reportsVisible(reportFeatures(undefined), [], []), false)
})
