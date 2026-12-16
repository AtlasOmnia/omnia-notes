// Reports lane: kept-report annotation drafts, annotation discovery, editable copy, Sidebar
// Reports link. Actual plugin.js + real React/React Query/jsdom; only the SDK, REST, storage
// and confirm() are synthetic boundaries. No live data, no network, no installs.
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
const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'hn-reports-lane-'))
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
    state: { profile: { get: () => W().activeProfile, listen: (cb) => { globalThis.__listeners.add(cb); return () => globalThis.__listeners.delete(cb) } } }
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
  .replace("from 'react'", `from ${dep('react')}`) + '\nexport { Sidebar as __Sidebar }\n')
let generation = 0
// A fresh module instance per test: module-level draft memory never carries between tests.
const freshPlugin = () => import(`${pathToFileURL(pluginFile).href}?t=${++generation}`)

globalThis.__listeners = new Set()
const clients = [], roots = []
globalThis.__switchProfile = (p) => {
  globalThis.__W.activeProfile = p
  for (const qc of clients) void qc.invalidateQueries()
  for (const cb of [...globalThis.__listeners]) cb(p)
}

function world(opts = {}) {
  const now = Date.now() / 1000
  const W = {
    activeProfile: 'default', calls: [], notices: [], confirms: [], confirmAnswer: true, store: new Map(),
    health: { ok: true, version: '0.2.3', features: { report_refs: 2, annotations: 1, typed_search: 1, search_filters: 1 }, inbox_bridge: { status: 'ready' } },
    folders: [{ id: 'notes', name: 'Notes', builtin: true }, { id: 'proj', name: 'Project Atlas', parent_id: null }],
    notes: [{ id: 'n1', folder_id: 'notes', title: 'Widgets plan', snippet: 'personal note', tags: [], created_at: now - 90, updated_at: now - 60, rev: 1, attachments: 0, html: '<div>Widgets plan</div>' }],
    refs: [{ id: 'r1', kind: 'inbox_report', folder_id: 'proj', ref: { inbox_profile_id: 'p1', item_id: 'i1', content_digest: DIGEST }, pinned: false, created_at: now - 30, updated_at: now - 30, deleted_at: null, rev: 1, phase: 'active', pending: null, annotation: { text: '', rev: 0 } }],
    restricted: [], profiles: {}, reportDigest: DIGEST,
    ...opts
  }
  W.ref = (id) => W.refs.find((r) => r.id === id)
  const report = () => ({
    id: 'i1', subject: 'Weekly metrics', title: 'Weekly metrics', content_digest: W.reportDigest, accepted_at: '1795386299052121000', sender: { profile_name: 'default' }, state: { is_read: true },
    attachments: [{ id: 'a1', filename: 'metrics.csv', size: 10, sha256: 'c'.repeat(64) }],
    body: '# Weekly metrics\n\n## Summary\n\nWidgets **42** — see [source](https://example.com/s) and [bad](javascript:alert(1)).\n\n<script>alert(1)</script> <img src=x onerror=alert(2)>\n\n- [x] shipped\n- [ ] follow up\n\n| metric | value |\n|---|---|\n| widgets | 42 |\n\n```\ncode <b>\n```'
  })
  W.rest = async (p0, o = {}) => {
    const profile = W.activeProfile
    const P = W.profiles[profile] || {}
    W.calls.push({ path: p0, opts: JSON.parse(JSON.stringify(o)), profile })
    if (W.hold) await W.hold
    const url = new URL(p0, 'http://x'), p = url.pathname, method = o.method || 'GET'
    let m
    if (p === '/health') return P.health || W.health
    if (p === '/state') return { folders: W.folders, notes: W.notes, smart_folders: [], lock_configured: false, report_refs: (P.refs || W.refs).map((r) => JSON.parse(JSON.stringify(r))), report_refs_restricted: P.restricted || W.restricted }
    if (p === '/report-refs/summaries') return { summaries: W.refs.filter((r) => r.phase === 'active').map((r) => ({ id: r.id, available: true, subject: 'Weekly metrics', sender_profile_name: 'default', accepted_at: '1795386299052121000' })) }
    if (p === '/attachments') return { attachments: [] }
    if (p === '/notes' && method === 'POST') {
      const note = { id: `copy${W.notes.length}`, folder_id: o.body.folder_id || 'notes', html: o.body.html || '', title: 'Weekly metrics', snippet: '', tags: [], created_at: Date.now() / 1000, updated_at: Date.now() / 1000, rev: 1, attachments: 0, pinned: false, deleted_at: null }
      W.notes.push(note)
      return { ...note }
    }
    if ((m = p.match(/^\/notes\/(\w+)$/)) && method === 'GET') { const n = W.notes.find((x) => x.id === m[1]); if (n) return { ...n } }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/report$/))) return { ref: W.ref(m[1]), report: report(), render: { format: 'markdown', trust: 'untrusted_report_body', html: false } }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/annotation$/)) && method === 'PUT') {
      const r = W.ref(m[1])
      if (o.body.base_rev !== r.annotation.rev) throw IPC(409, { code: 'stale_annotation', current: r.annotation })
      r.annotation = { text: o.body.text, rev: r.annotation.rev + 1 }
      return JSON.parse(JSON.stringify(r))
    }
    throw IPC(404, `unexpected ${method} ${p0}`)
  }
  return W
}

const settle = (ms = 30) => React.act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
const btn = (label) => qa('button').find((b) => b.textContent.trim() === label)
const area = () => q('.hn-ann textarea')
const reportRow = () => q('.hn-row-report[data-ref-id="r1"]')
const noteRow = (title) => qa('.hn-row').find((r) => r.querySelector('.hn-row-title')?.textContent.trim() === title)
async function press(el) { assert.ok(el, 'element present'); await React.act(async () => { el.click() }); await settle() }
async function type(el, value) {
  assert.ok(el, 'field present')
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(el, value)
    el.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
  await settle()
}
async function refresh(qc) { await React.act(async () => { await qc.invalidateQueries() }); await settle(60) }
async function switchProfile(p) { await React.act(async () => { globalThis.__switchProfile(p) }); await settle(120) }
const writes = (W, re) => W.calls.filter((c) => c.opts.method && c.opts.method !== 'GET' && re.test(c.path))

async function mount(W) {
  const mod = await freshPlugin()
  globalThis.__W = W
  window.confirm = (msg) => { W.confirms.push(msg); return typeof W.confirmAnswer === 'function' ? W.confirmAnswer(msg) : W.confirmAnswer }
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
  return { mod, qc, root }
}
test.afterEach(async () => {
  while (roots.length) { const r = roots.pop(); try { await React.act(async () => r.unmount()) } catch { /* gone */ } }
  while (clients.length) clients.pop().clear()
  globalThis.__listeners.clear()
})

// Nothing typed into an annotation may reach durable browser or plugin storage.
function assertNoDurableDraft(W, needle) {
  const values = [...Object.keys(localStorage).map((k) => localStorage.getItem(k)), ...Object.keys(sessionStorage).map((k) => sessionStorage.getItem(k)), ...[...W.store.values()].map((v) => JSON.stringify(v))]
  assert.ok(!values.some((v) => String(v).includes(needle)), 'draft text never written to durable storage')
}

test('unsaved annotation survives navigating to a note and back; saving clears the draft', async () => {
  const W = world()
  await mount(W)
  await press(reportRow())
  await type(area(), 'DRAFT-ONE unsaved thought')
  await press(noteRow('Widgets plan'))
  assert.equal(area(), null, 'the report pane really unmounted')
  await press(reportRow())
  assert.equal(area().value, 'DRAFT-ONE unsaved thought', 'draft restored after navigation')
  assert.match(q('.hn-ann').textContent, /Unsaved annotation restored/)
  assert.ok(!btn('Save annotation').disabled, 'restored draft can be saved')
  assert.deepEqual(writes(W, /annotation/), [], 'navigation never saves on the user’s behalf')
  assertNoDurableDraft(W, 'DRAFT-ONE')
  await press(btn('Save annotation'))
  assert.deepEqual(writes(W, /annotation/).at(-1).opts.body, { base_rev: 0, text: 'DRAFT-ONE unsaved thought' })
  await press(noteRow('Widgets plan')); await press(reportRow())
  assert.equal(area().value, 'DRAFT-ONE unsaved thought', 'server text after save')
  assert.doesNotMatch(q('.hn-ann').textContent, /restored/)
  assert.equal(btn('Save annotation').disabled, true, 'no stale draft remains')
})

test('discarding a restored draft forgets it; unchanged text is not kept as a draft', async () => {
  const W = world()
  W.refs[0].annotation = { text: 'Server note', rev: 2 }
  await mount(W)
  await press(reportRow())
  await type(area(), 'Edited locally')
  await press(noteRow('Widgets plan')); await press(reportRow())
  await press(btn('Discard changes'))
  assert.equal(area().value, 'Server note')
  await press(noteRow('Widgets plan')); await press(reportRow())
  assert.equal(area().value, 'Server note')
  await type(area(), 'Server note x'); await type(area(), 'Server note')
  await press(noteRow('Widgets plan')); await press(reportRow())
  assert.doesNotMatch(q('.hn-ann').textContent, /restored/, 'typing back to the saved text is not a draft')
  assert.deepEqual(writes(W, /annotation/), [])
})

test('a restored draft keeps its base revision: a remote change forces an explicit conflict choice', async () => {
  const W = world()
  const { qc } = await mount(W)
  await press(reportRow())
  await type(area(), 'MINE')
  await press(noteRow('Widgets plan'))
  W.refs[0].annotation = { text: 'Phone edit', rev: 3 }
  await refresh(qc)
  await press(reportRow())
  assert.equal(area().value, 'MINE')
  assert.match(q('.hn-ann').textContent, /also changed elsewhere/)
  await press(btn('Save annotation'))
  assert.equal(writes(W, /annotation/).at(-1).opts.body.base_rev, 0, 'saves against the revision the draft was based on')
  assert.match(q('.hn-conflict').textContent, /Phone edit/)
  assert.equal(W.refs[0].annotation.text, 'Phone edit', 'remote text not overwritten')
  assert.equal(area().value, 'MINE')
  await press(noteRow('Widgets plan')); await press(reportRow())
  assert.equal(area().value, 'MINE', 'draft still kept after the conflict')
  await press(btn('Save annotation'))
  await press(btn('Replace with mine'))
  assert.deepEqual(writes(W, /annotation/).at(-1).opts.body, { base_rev: 3, text: 'MINE' })
  assert.equal(W.refs[0].annotation.text, 'MINE')
})

test('drafts are scoped to the Desktop profile they were typed under and never leak', async () => {
  const W = world()
  W.profiles = { worker: { refs: W.refs } }
  await mount(W)
  await press(reportRow())
  await type(area(), 'DEFAULT-DRAFT')
  await switchProfile('worker')
  if (!area()) await press(reportRow())
  assert.equal(area().value, '', 'worker never sees default’s draft')
  await type(area(), 'WORKER-DRAFT')
  await switchProfile('default')
  if (!area()) await press(reportRow())
  assert.equal(area().value, 'DEFAULT-DRAFT')
  await switchProfile('worker')
  if (!area()) await press(reportRow())
  assert.equal(area().value, 'WORKER-DRAFT')
  assert.deepEqual(writes(W, /annotation/), [])
  assertNoDurableDraft(W, 'DRAFT')
})

test('access loss keeps the unsaved text readable but never saves it', async () => {
  const W = world()
  const { qc } = await mount(W)
  await press(reportRow())
  await type(area(), 'Keep me')
  W.refs[0].deleted_at = Date.now() / 1000; W.refs[0].rev = 2
  await refresh(qc)
  if (!area()) await press(reportRow())
  assert.equal(area().value, 'Keep me')
  assert.equal(area().readOnly, true)
  assert.equal(area().disabled, false, 'still selectable for copying')
  assert.equal(btn('Save annotation').disabled, true)
  assert.match(q('.hn-ann').textContent, /can’t be saved.*Recently Deleted/)
  await press(btn('Discard changes'))
  assert.equal(area().value, '')
  assert.equal(area().disabled, true)
  assert.deepEqual(writes(W, /annotation/), [])
})

test('annotation is discoverable from the report toolbar and reflects its state', async () => {
  const W = world()
  await mount(W)
  await press(reportRow())
  const jump = btn('Add annotation')
  assert.ok(jump, 'toolbar offers the annotation')
  assert.equal(jump.getAttribute('aria-controls'), area().id)
  await press(jump)
  assert.equal(document.activeElement, area(), 'focus moves into the annotation')
  await type(area(), 'x')
  assert.ok(btn('Annotation · unsaved'), 'unsaved state visible without scrolling')
  await press(btn('Save annotation'))
  assert.ok(btn('Annotation'), 'existing annotation label')
})

test('explicit editable copy creates one ordinary note from safe text; source untouched', async () => {
  const W = world()
  W.refs[0].annotation = { text: 'PRIVATE ANNOTATION', rev: 1 }
  W.confirmAnswer = false
  const { qc } = await mount(W)
  await press(reportRow())
  await press(btn('Make editable copy…'))
  assert.equal(W.confirms.length, 1)
  assert.match(W.confirms[0], /Weekly metrics/)
  assert.match(W.confirms[0], /Project Atlas/)
  assert.match(W.confirms[0], /unchanged in the Inbox/)
  assert.match(W.confirms[0], /not copied/)
  assert.deepEqual(writes(W, /./), [], 'cancel writes nothing')
  W.confirmAnswer = true
  await press(btn('Make editable copy…')); await settle(60)
  const posts = writes(W, /./)
  assert.equal(posts.length, 1, 'exactly one write')
  assert.equal(posts[0].path, '/notes'); assert.equal(posts[0].opts.method, 'POST')
  assert.deepEqual(Object.keys(posts[0].opts.body).sort(), ['folder_id', 'html'])
  assert.equal(posts[0].opts.body.folder_id, 'proj', 'copy lands in the report’s folder')
  const html = posts[0].opts.body.html
  assert.match(html, /^<h1>Weekly metrics<\/h1>/)
  assert.match(html, /Widgets <b>42<\/b>/)
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/, 'raw HTML stays visible text')
  assert.match(html, /&lt;img src=x onerror=alert\(2\)&gt;/, 'an injected tag is inert text')
  assert.doesNotMatch(html, /<script|<img|<a\b|javascript:|href=/i)
  const parsed = new window.DOMParser().parseFromString(html, 'text/html')
  assert.equal(parsed.querySelectorAll('script, img, a, iframe, [onerror]').length, 0, 'no active elements after parsing')
  assert.match(html, /source \(https:\/\/example\.com\/s\)/)
  assert.match(html, /<ul class="hn-checklist"><li data-checked="true">shipped<\/li><li data-checked="false">follow up<\/li><\/ul>/)
  assert.match(html, /<table class="hn-table">/)
  assert.match(html, /<pre>code &lt;b&gt;<\/pre>/)
  assert.doesNotMatch(html, /PRIVATE ANNOTATION|metrics\.csv/, 'annotation and files are not copied')
  assert.match(html, /<h2>Summary<\/h2>/)
  assert.ok(W.notices.some((n) => n.kind === 'success' && /editable copy/i.test(n.message)), JSON.stringify(W.notices))
  assert.ok(qc.getQueryData(['hermes-notes', 'note', posts[0].opts.body ? W.notes.at(-1).id : '']), 'new note cached for opening')
  assert.equal(W.refs[0].rev, 1); assert.equal(W.refs[0].annotation.text, 'PRIVATE ANNOTATION')
})

test('editable copy is offered only for an eligible, verified, own, active report', async () => {
  const W = world({ reportDigest: 'd'.repeat(64) })
  await mount(W)
  await press(reportRow())
  assert.equal(btn('Make editable copy…'), undefined, 'edition mismatch: no copy')
  const T = world()
  T.refs[0].deleted_at = 5
  await mount(T)
  await press(qa('.hn-folder').find((f) => f.textContent.includes('Recently Deleted')))
  await press(reportRow())
  assert.ok(q('.hn-report'))
  assert.equal(btn('Make editable copy…'), undefined, 'trashed: no copy')
  const R = world({ health: { ok: true, version: '0.2.3', features: { report_refs: 2, membership_write_authority: 1 }, inbox_bridge: { status: 'ready', owner_configured: true } } })
  R.refs[0].placed_by_profile = 'worker'
  await mount(R)
  await press(reportRow())
  assert.match(q('.hn-report').textContent, /read-only here/)
  assert.equal(btn('Make editable copy…'), undefined, 'another profile’s membership: no copy')
  const X = world({ refs: [], restricted: [{ id: 'rX', inbox_profile_id: 'p2', code: 'reader_profile_denied', status: 403 }] })
  await mount(X)
  await press(q('.hn-row-restricted[data-ref-id="rX"]'))
  assert.equal(btn('Make editable copy…'), undefined, 'restricted: no copy')
  for (const w of [W, T, R, X]) assert.deepEqual(writes(w, /./), [])
})

test('editable copy is not sent when the Desktop profile changes before it starts', async () => {
  const W = world()
  W.profiles = { worker: { refs: W.refs } }
  W.confirmAnswer = () => { globalThis.__switchProfile('worker'); return true }
  await mount(W)
  await press(reportRow())
  await press(btn('Make editable copy…')); await settle(60)
  assert.deepEqual(writes(W, /./), [])
  assert.ok(W.notices.some((n) => /profile changed/i.test(n.message)), JSON.stringify(W.notices))
})

test('reportCopyHtml: bounded, escaped, headings capped, links as text', async () => {
  const { reportCopyHtml, REPORT_COPY_MAX_BYTES } = await freshPlugin()
  const html = reportCopyHtml({ subject: 'A <b>', body: '#### deep\n\n> quoted [x](javascript:1)\n\n---\n\n1. one\n2. two' })
  assert.match(html, /^<h1>A &lt;b&gt;<\/h1>/)
  assert.match(html, /<h3>deep<\/h3>/)
  assert.match(html, /<blockquote><div>quoted x<\/div><\/blockquote>/)
  assert.match(html, /<ol><li>one<\/li><li>two<\/li><\/ol>/)
  assert.doesNotMatch(html, /javascript/)
  assert.equal(reportCopyHtml({ subject: 'big', body: 'x'.repeat(REPORT_COPY_MAX_BYTES) }), null, 'over the note size limit: refused, not truncated')
  assert.equal(reportCopyHtml(null), null)
})

test('Sidebar shows a Reports link (__reports__) only when kept reports are enabled', async () => {
  const mod = await freshPlugin()
  const W = world(); globalThis.__W = W
  mod.default.register({ register() {}, rest: W.rest, storage: { get: (k, d) => d, set() {} } })
  const selected = []
  const state = { folders: W.folders, notes: W.notes, smart_folders: [] }
  const rows = mod.refRows([...W.refs, { ...W.refs[0], id: 'r2', deleted_at: 9 }], {})
  const qc = new rq.QueryClient(); clients.push(qc)
  document.body.innerHTML = '<div id="root"></div>'
  const root = client.createRoot(document.getElementById('root')); roots.push(root)
  const render = (folderId, reports) => React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, React.createElement(mod.__Sidebar, { state, folderId, reports, onSelect: (id) => selected.push(id) }))) })
  await render('__all__', null)
  assert.equal(qa('.hn-folder').find((f) => /^Reports/.test(f.textContent)), undefined, 'hidden without the reports feature')
  await render('__all__', { rows, restricted: [], bridgeCode: null })
  const link = () => qa('.hn-folder').find((f) => /^Reports/.test(f.textContent))
  assert.equal(link().textContent, 'Reports1', 'counts live kept reports only')
  assert.equal(link().getAttribute('aria-current'), null)
  await press(link())
  assert.deepEqual(selected, ['__reports__'])
  await render('__reports__', { rows, restricted: [], bridgeCode: null })
  assert.ok(link().classList.contains('is-active'))
  assert.equal(mod.REPORTS_FOLDER, '__reports__')
})
