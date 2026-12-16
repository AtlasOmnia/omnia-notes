// List lane: actual NoteList / NotesPage with real React, React Query and jsdom.
// Only SDK REST, storage and the clock are synthetic boundaries; no live data or network.
import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { createWorld, NOW, SORT_KEY } from './fixtures.mjs'
const req = createRequire(`${process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'}/`)
const { JSDOM } = req('jsdom')
const dom = new JSDOM('<!doctype html><html><head></head><body></body></html>', { url: 'http://synthetic.local', pretendToBeVisual: true })
for (const key of ['window', 'document', 'navigator', 'HTMLElement', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'getComputedStyle', 'DOMParser', 'localStorage', 'requestAnimationFrame', 'cancelAnimationFrame']) Object.defineProperty(globalThis, key, { value: dom.window[key], configurable: true, writable: true })
globalThis.IS_REACT_ACT_ENVIRONMENT = true
const React = req('react'), jsxrt = req('react/jsx-runtime'), client = req('react-dom/client'), rq = req('@tanstack/react-query')
const src = readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
class FixedDate extends Date { constructor(...args) { super(...(args.length ? args : [NOW])) } static now() { return NOW } }
const mounted = []
const tick = (ms = 25) => React.act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const copy = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)))
const T = NOW / 1000

/** Synthetic world that accepts note PUT/DELETE in memory, with per-note failures. */
function mutableWorld({ fail = {}, attachments = [] } = {}) {
  const W = createWorld(), base = W.rest
  W.mutations = []; W.fail = fail; W.failSave = false
  W.rest = async (path, options = {}) => {
    const url = new URL(path, 'http://synthetic.local')
    if (url.pathname === '/attachments' && (!options.method || options.method === 'GET')) { W.calls.push({ path }); return { attachments: copy(attachments) } }
    if (options.method && options.method !== 'GET') {
      W.calls.push({ path, ...copy(options) })
      const m = url.pathname.match(/^\/notes\/([^/]+)$/)
      W.mutations.push({ path, method: options.method, body: copy(options.body) })
      if (!m) throw new Error(`Unexpected mutation ${path}`)
      const n = W.data.notes.find((x) => x.id === m[1])
      if (!n) throw new Error('404: not found')
      if (options.method === 'PUT' && options.body?.html !== undefined && W.failSave) throw new Error('offline')
      if (W.fail[n.id]) throw new Error(W.fail[n.id])
      if (options.method === 'PUT') { Object.assign(n, options.body.html !== undefined ? { html: options.body.html } : {}, options.body.folder_id ? { folder_id: options.body.folder_id } : {}, { rev: n.rev + 1, updated_at: T }); return copy(n) }
      if (options.method === 'DELETE') { n.deleted_at = T; return { ok: true } }
    }
    return base(path, options)
  }
  return W
}

async function load() {
  const sdk = {
    ...rq, ROUTES_AREA: 'routes', SIDEBAR_NAV_AREA: 'nav', PALETTE_AREA: 'palette',
    host: { state: { profile: { get: () => 'synthetic', listen: () => () => {} } }, notify: (n) => load.world?.notices.push(n), navigate() {} },
    Button: ({ children, ...p }) => jsxrt.jsx('button', { ...p, children }),
    Codicon: () => null, GlyphSpinner: () => jsxrt.jsx('span', { children: 'Loading' }),
    ErrorState: ({ title, description }) => jsxrt.jsxs('div', { role: 'alert', children: [title, description] })
  }
  const context = vm.createContext({ console, Date: FixedDate, Set, Map, Object, Array, String, Math, JSON, Promise, setTimeout, clearTimeout, setInterval, clearInterval, TextEncoder, TextDecoder, btoa, atob, Uint8Array, crypto: globalThis.crypto, Error, Number, URL, Blob, window, document, navigator, HTMLElement, Node, DOMParser, localStorage, requestAnimationFrame, cancelAnimationFrame, getComputedStyle, AbortController })
  const mod = new vm.SourceTextModule(src + '\nexport { NoteList };', { context })
  await mod.link(async (spec) => {
    const values = spec === '@hermes/plugin-sdk' ? sdk : spec === 'react' ? React : jsxrt
    return new vm.SyntheticModule(Object.keys(values), function () { for (const [k, v] of Object.entries(values)) this.setExport(k, v) }, { context })
  })
  await mod.evaluate()
  return mod.namespace
}
async function mount(world = mutableWorld(), { listOnly = false, props = {} } = {}) {
  load.world = world
  const ns = await load(), regs = []
  ns.default.register({ register: (r) => regs.push(r), rest: (...a) => world.rest(...a), get storage() { return world.storage } })
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
  const el = document.createElement('div'); document.body.append(el)
  const root = client.createRoot(el)
  const extra = typeof props === 'function' ? props(ns) : props
  const render = (more = {}) => listOnly ? React.createElement(ns.NoteList, { state: world.data, folderId: '__all__', query: '', onSelectNote() {}, onNewNote() {}, setQuery() {}, ...extra, ...more }) : regs.find((r) => r.id === 'route').render()
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, render())) })
  await tick()
  const h = {
    ns, world, root, el, qc,
    async rerender(more) { await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, render(more))) }); await tick() },
    async unmount() { await React.act(async () => root.unmount()); qc.clear(); el.remove() }
  }
  mounted.push(h)
  return h
}
test.afterEach(async () => { while (mounted.length) { const h = mounted.pop(); if (h.el.isConnected) await h.unmount() } localStorage.clear() })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
const titles = () => qa('.hn-root > .hn-col .hn-row-title, body > div > .hn-col .hn-row-title').map((e) => e.textContent.trim())
const row = (title) => qa('.hn-row').find((e) => e.querySelector('.hn-row-title')?.textContent.trim() === title)
const button = (text) => qa('button').find((b) => b.textContent.trim() === text || b.getAttribute('aria-label') === text)
const sortSelect = () => qa('label').find((l) => l.firstChild?.textContent.trim() === 'Sort by')?.querySelector('select')
async function select(el, value) { assert.ok(el, 'select exists'); await React.act(async () => { el.value = value; el.dispatchEvent(new window.Event('change', { bubbles: true })) }); await tick() }
async function click(el, init = {}) { assert.ok(el, 'clickable exists'); await React.act(async () => el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true, ...init }))); await tick() }
async function key(el, k) { await React.act(async () => el.dispatchEvent(new window.KeyboardEvent('keydown', { key: k, bubbles: true }))); await tick() }
const reportsProp = (ns, extraRefs = [], summaries = {}) => {
  const W = createWorld()
  const refs = [...W.data.report_refs, ...extraRefs]
  return { rows: ns.refRows(refs, { r1: { available: true, subject: 'Kept synthetic report', accepted_at: '1800000000000000000', sender_profile_name: 'Demo sender' }, ...summaries }), restricted: [], bridgeCode: null }
}

test('order, title and grouping helpers keep defaults, the clock contract and immutability', async () => {
  const ns = await load(), W = createWorld()
  const notes = W.data.notes.filter((n) => !n.deleted_at)
  notes.forEach(Object.freeze); Object.freeze(notes)
  const shape = (g) => JSON.parse(JSON.stringify(g.map((x) => [x.name, x.notes.map((n) => n.id)])))
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'modified', 'desc')), shape(ns.groupNotes(notes, NOW)))
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'modified', 'bogus')), shape(ns.groupNotes(notes, NOW)), 'invalid order falls back to newest first')
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'modified', 'asc')), [['Pinned', ['p2', 'p1']], ['Previous 7 Days', ['c']], ['Today', ['b', 'a']]])
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'created', 'title-asc')), [['Pinned', ['p2', 'p1']], ['Title A–Z', ['a', 'b', 'c']]])
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'created', 'title-desc')), [['Pinned', ['p1', 'p2']], ['Title Z–A', ['c', 'b', 'a']]])
  assert.deepEqual(notes.map((n) => n.id), ['p1', 'p2', 'a', 'b', 'c'])
  const numeric = ns.sortListNotes([{ id: '10', title: 'Item 10' }, { id: '2', title: 'item 2' }, { id: 'e' }], 'modified', 'title-asc').map((n) => n.id)
  assert.deepEqual(JSON.parse(JSON.stringify(numeric)), ['2', '10', 'e'], 'numeric, case-insensitive; untitled sorts as New Note')
  assert.equal(ns.noteListOrder('title-asc'), 'title-asc'); assert.equal(ns.noteListOrder({}), 'desc')
  assert.equal(ns.listDensity('gallery'), 'gallery'); assert.equal(ns.listDensity('huge'), 'standard')
  assert.equal(ns.noteDisplayTitle({ title: '' }), 'New Note'); assert.equal(ns.noteDisplayTitle({ locked: true }), 'Locked Note')
})

test('search helpers highlight safely and explain matches only from available metadata', async () => {
  const ns = await load()
  const parts = (t, s) => JSON.parse(JSON.stringify(ns.highlightParts(t, s)))
  assert.deepEqual(parts('Widget <b>widget</b>', 'WIDGET'), [{ text: 'Widget', hit: true }, { text: ' <b>', hit: false }, { text: 'widget', hit: true }, { text: '</b>', hit: false }])
  assert.deepEqual(parts('plain', ''), [{ text: 'plain', hit: false }])
  assert.equal(ns.matchExcerpt('x'.repeat(80) + ' needle ' + 'y'.repeat(80), 'needle', 10), '…xxxxxxxxx needle yyyyyyyyy…')
  const note = { id: 'n', title: 'Budget', snippet: 'Quarterly widget numbers', tags: ['finance'] }
  const m = (r, s, o) => JSON.parse(JSON.stringify(ns.searchMatch(r, s, o)))
  assert.deepEqual(m(note, 'widget'), { title: false, field: 'text', text: 'Quarterly widget numbers' })
  assert.deepEqual(m(note, 'plan', { attachments: ['Plan-v2.pdf'] }), { title: false, field: 'attachment', text: 'Plan-v2.pdf' })
  assert.deepEqual(m(note, 'fin'), { title: false, field: 'tag', text: '#finance' })
  assert.deepEqual(m(note, 'budget'), { title: true, field: 'title', text: '' })
  assert.deepEqual(m(note, 'zebra'), { title: false, field: 'body', text: 'Matched in note text' })
  assert.deepEqual(m({ kind: 'report', title: 'Weekly' }, 'zebra', { refMatched: ['annotation'] }), { title: false, field: 'annotation', text: 'Matched in your annotation' })
  assert.deepEqual(m({ kind: 'report', title: 'Weekly' }, 'zebra', { refMatched: ['report'] }), { title: false, field: 'report', text: 'Matched in report text' })
  assert.equal(ns.searchMatch(note, '  '), null)
  const rows = reportsProp(ns, [{ id: 'r2', folder_id: 'notes', created_at: 1, updated_at: 1, phase: 'active', ref: {} }], { r2: { available: true, subject: 'Ops', sender_profile_name: 'Ops agent' } }).rows
  assert.deepEqual(JSON.parse(JSON.stringify(ns.reportAgents(rows))), ['Demo sender', 'Ops agent'])
  assert.equal(ns.bulkEligible({ id: 'x' }), true)
  for (const bad of [{ kind: 'report' }, { deleted_at: 1 }, { locked: true }, null]) assert.equal(ns.bulkEligible(bad), false)
  assert.equal(ns.bulkResultText('move', { done: 2, failed: [], skipped: [], target: 'Project' }), 'Moved 2 notes to “Project”.')
  assert.equal(ns.bulkResultText('trash', { done: 1, failed: [{ title: 'B', reason: 'offline' }], skipped: [{ title: 'A', reason: 'unsaved' }] }),
    'Moved 1 note to Recently Deleted. Couldn’t delete “B” (offline). Skipped “A” (unsaved).')
  assert.equal(ns.bulkResultText('move', { done: 0, failed: [{ title: 'B', reason: 'x' }] }), 'No notes were moved. Couldn’t move “B” (x).')
})

test('density, order and pinned collapse persist through real remount; Sort by keeps its two options', async () => {
  const W = mutableWorld()
  const h = await mount(W)
  const col = () => q('.hn-root > .hn-col.hn-notelist')
  assert.ok(col().classList.contains('is-standard'))
  assert.deepEqual([...sortSelect().options].map((o) => o.textContent), ['Date modified', 'Date created'])
  assert.deepEqual([...q('select[aria-label="Order"]').options].map((o) => o.value), ['desc', 'asc', 'title-asc', 'title-desc'])
  await select(q('select[aria-label="List view"]'), 'compact')
  assert.ok(col().classList.contains('is-compact'))
  assert.equal(row('Alpha revised today').querySelectorAll('.hn-row-meta span').length, 1, 'compact rows show only the date')
  await select(q('select[aria-label="Order"]'), 'title-asc')
  assert.deepEqual(titles(), ['Pinned newer creation', 'Pinned older creation', 'Alpha revised today', 'Beta created today', 'Kept synthetic report', 'Project only'])
  const pin = qa('.hn-section-toggle').find((b) => b.textContent.startsWith('Pinned'))
  assert.equal(pin.getAttribute('aria-expanded'), 'true')
  await click(pin)
  assert.equal(pin.getAttribute('aria-expanded'), 'false')
  assert.match(pin.textContent, /Pinned\s*2/)
  assert.ok(!titles().includes('Pinned older creation'), 'collapsed pinned rows hidden')
  await h.unmount()
  await mount(W)
  assert.ok(col().classList.contains('is-compact'))
  assert.equal(q('select[aria-label="Order"]').value, 'title-asc')
  assert.equal(q('.hn-section-toggle').getAttribute('aria-expanded'), 'false')
  await select(q('select[aria-label="List view"]'), 'gallery')
  assert.ok(col().classList.contains('is-gallery') && q('.hn-group-items'))
  const keys = W.prefWrites.map(([k]) => k)
  for (const k of ['note-list-density', 'note-list-order', 'note-list-pinned-collapsed']) assert.ok(keys.includes(k), k)
  assert.ok(!keys.includes(SORT_KEY), 'date field preference untouched')
  assert.deepEqual(W.mutations, [])
})

test('list preferences survive throwing or missing storage', async () => {
  for (const mode of ['throw', 'missing']) {
    const W = mutableWorld()
    if (mode === 'missing') W.storage = undefined
    else W.storage = { get() { throw new Error('blocked') }, set() { throw new Error('full') } }
    const h = await mount(W, { listOnly: true })
    assert.equal(q('select[aria-label="List view"]').value, 'standard')
    await select(q('select[aria-label="Order"]'), 'asc')
    assert.equal(q('select[aria-label="Order"]').value, 'asc')
    await click(q('.hn-section-toggle'))
    assert.equal(q('.hn-section-toggle').getAttribute('aria-expanded'), 'false')
    await h.unmount()
  }
})

test('title tooltip and a clearly labelled New Note that explains disabled views', async () => {
  let created = 0
  const h = await mount(mutableWorld(), { listOnly: true, props: { onNewNote: () => created++ } })
  assert.equal(row('Alpha revised today').querySelector('.hn-row-title').getAttribute('title'), 'Alpha revised today')
  const nb = q('button.hn-new-note')
  assert.equal(nb.getAttribute('aria-label'), 'New Note'); assert.match(nb.textContent, /New Note/)
  await click(nb); assert.equal(created, 1)
  await h.rerender({ folderId: '__trash__' })
  assert.ok(q('button.hn-new-note').disabled); assert.match(q('button.hn-new-note').title, /Recently Deleted/)
  await h.rerender({ folderId: '__reports__' })
  assert.ok(q('button.hn-new-note').disabled); assert.match(q('button.hn-new-note').title, /Reports/)
})

test('multi-select move asks first, never writes on cancel, and keeps failures selected', async () => {
  const W = mutableWorld({ fail: { b: '503: backend busy' } })
  W.data.notes.push({ id: 'L', title: 'Locked one', locked: true, folder_id: 'notes', created_at: T, updated_at: T - 60, rev: 1, tags: [], snippet: 'Locked' })
  await mount(W)
  const sel = button('Select'); assert.equal(sel.getAttribute('aria-pressed'), 'false')
  await click(sel)
  assert.equal(button('Select').getAttribute('aria-pressed'), 'true')
  assert.equal(row('Locked one').getAttribute('aria-pressed'), null, 'locked notes are not selectable')
  assert.equal(q('.hn-row-report').getAttribute('aria-pressed'), null, 'reports are not selectable')
  await click(row('Alpha revised today')); await click(row('Beta created today'))
  assert.equal(row('Alpha revised today').getAttribute('aria-pressed'), 'true')
  assert.ok(!q('.hn-editor'), 'select mode toggles instead of opening')
  assert.match(q('.hn-bulk').textContent, /2 selected/)
  const move = button('Move'); assert.ok(move.disabled, 'move needs a target')
  await select(q('select[aria-label="Move selected notes to folder"]'), 'proj')
  await click(button('Move'))
  const dlg = q('[role="alertdialog"]'); assert.match(dlg.textContent, /Move 2 notes to “Project”\?/)
  assert.deepEqual(W.mutations, [], 'nothing written before confirmation')
  await click(button('Cancel'))
  assert.ok(!q('[role="alertdialog"]')); assert.deepEqual(W.mutations, [])
  await click(button('Move'))
  await click(qa('[role="alertdialog"] button').find((b) => b.textContent === 'Move notes'))
  await tick(60)
  assert.deepEqual(W.mutations.map((m) => [m.method, m.path, m.body]), [['PUT', '/notes/a', { folder_id: 'proj' }], ['PUT', '/notes/b', { folder_id: 'proj' }]])
  const status = q('.hn-list-status.is-error')
  assert.match(status.textContent, /Moved 1 note to “Project”\. Couldn’t move “Beta created today” \(503: backend busy\)\./)
  assert.ok(W.notices.some((n) => n.kind === 'error'))
  assert.equal(row('Beta created today').getAttribute('aria-pressed'), 'true', 'failed note stays selected for retry')
  assert.match(q('.hn-bulk').textContent, /1 selected/)
  await key(q('.hn-notelist .hn-scroll'), 'Escape')
  assert.ok(!q('.hn-bulk'), 'Escape clears the selection')
})

test('ctrl/cmd and shift click select ranges of ordinary notes only', async () => {
  const W = mutableWorld()
  await mount(W)
  await click(row('Pinned older creation'), { metaKey: true })
  assert.ok(row('Pinned older creation').classList.contains('is-selected'))
  await click(row('Beta created today'), { shiftKey: true })
  const picked = qa('.hn-row.is-selected .hn-row-title').map((e) => e.textContent)
  assert.deepEqual(picked, ['Pinned older creation', 'Pinned newer creation', 'Alpha revised today', 'Beta created today'], 'report row in the range is skipped')
  await click(row('Alpha revised today'), { ctrlKey: true })
  assert.ok(!row('Alpha revised today').classList.contains('is-selected'))
  assert.deepEqual(W.mutations, [])
})

test('bulk trash skips a closed note with a recovery draft', async () => {
  const W = mutableWorld()
  const { ns } = await mount(W)
  ns.writeBackup(localStorage, 'a', '<div>recover me</div>', 1)
  await click(button('Select')); await click(row('Alpha revised today'))
  await click(button('Move selected notes to Recently Deleted'))
  await click(qa('[role="alertdialog"] button').find((b) => b.textContent === 'Move to Recently Deleted'))
  await tick(80)
  assert.deepEqual(W.mutations, [])
  assert.match(q('.hn-list-status').textContent, /latest edits/)
})

test('bulk trash saves the open note first and skips it while its edits are unsaved', async () => {
  const W = mutableWorld()
  W.failSave = true
  await mount(W)
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor'); assert.ok(editor)
  editor.innerHTML += '<div>Unsaved witness</div>'
  await React.act(async () => editor.dispatchEvent(new window.Event('input', { bubbles: true })))
  await click(button('Select'))
  await click(row('Alpha revised today')); await click(row('Beta created today'))
  await click(button('Move selected notes to Recently Deleted'))
  assert.match(q('[role="alertdialog"]').textContent, /Move 2 notes to Recently Deleted\?.*open note is saved first/)
  await click(qa('[role="alertdialog"] button').find((b) => b.textContent === 'Move to Recently Deleted'))
  await tick(80)
  const seq = W.mutations.map((m) => [m.method, m.path, m.body?.html !== undefined ? 'html' : m.body])
  assert.deepEqual(seq[0], ['PUT', '/notes/a', 'html'], 'flushed the open editor before deleting')
  assert.ok(!W.mutations.some((m) => m.method === 'DELETE' && m.path === '/notes/a'), 'unsaved open note never trashed')
  assert.ok(W.mutations.some((m) => m.method === 'DELETE' && m.path === '/notes/b'))
  assert.match(q('.hn-list-status').textContent, /Skipped “Alpha revised today” \(its latest edits aren’t saved yet\)/)
  assert.ok(q('.hn-editor') === editor, 'same editor stays mounted'); assert.match(editor.innerHTML, /Unsaved witness/)
})

test('bulk trash of the saved open note closes its editor after the delete succeeds', async () => {
  const W = mutableWorld()
  await mount(W)
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor')
  editor.innerHTML += '<div>Saved witness</div>'
  await React.act(async () => editor.dispatchEvent(new window.Event('input', { bubbles: true })))
  await click(row('Alpha revised today'), { metaKey: true })
  await click(button('Move selected notes to Recently Deleted'))
  await click(qa('[role="alertdialog"] button').find((b) => b.textContent === 'Move to Recently Deleted'))
  await tick(80)
  const seq = W.mutations.map((m) => [m.method, m.path])
  assert.deepEqual(seq.slice(0, 2), [['PUT', '/notes/a'], ['DELETE', '/notes/a']])
  assert.match(W.data.notes.find((n) => n.id === 'a').html, /Saved witness/, 'edits reached the server before trash')
  assert.ok(!q('.hn-editor'), 'editor closed')
  assert.match(q('.hn-list-status').textContent, /Moved 1 note to Recently Deleted\./)
})

test('search: scope, quick kinds, highlights and attachment/body/report match explanations', async () => {
  const W = mutableWorld({ attachments: [{ id: 'att1', note_id: 'c', filename: 'Widget-budget.pdf', kind: 'file', size: 10, created_at: T }] })
  const search = { ids: ['c', 'b'], results: [{ type: 'note', id: 'c' }, { type: 'note', id: 'b' }, { type: 'report_ref', id: 'r1', matched: ['annotation'] }], report_search: { status: 'ok', stores: [] } }
  let scopes = []
  await mount(W, { listOnly: true, props: (ns) => ({ folderId: 'proj', query: 'widget', searchIds: search.ids, search, reports: reportsProp(ns), onSearchScope: (s) => scopes.push(s) }) })
  await tick(50)
  assert.deepEqual(titles().sort(), ['Beta created today', 'Kept synthetic report', 'Project only'])
  const cRow = row('Project only')
  assert.deepEqual(qa('.hn-row mark').map((m) => m.textContent), ['Widget'])
  assert.match(cRow.querySelector('.hn-row-match').textContent, /Widget-budget\.pdf/)
  assert.match(row('Beta created today').querySelector('.hn-row-match').textContent, /Matched in note text/)
  assert.match(row('Kept synthetic report').textContent, /Matched in your annotation/)
  assert.ok(q('[role="group"][aria-label="Search scope"]'))
  assert.deepEqual(qa('[aria-label="Search scope"] button').map((b) => [b.textContent, b.getAttribute('aria-pressed')]), [['All Notes', 'true'], ['Project', 'false']])
  await click(qa('[aria-label="Search scope"] button')[1])
  assert.deepEqual(titles(), ['Project only'])
  assert.deepEqual(scopes.at(-1), 'proj')
  await click(qa('[aria-label="Search scope"] button')[0])
  assert.equal(scopes.at(-1), null)
  const kind = (label) => qa('[aria-label="Result kind"] button').find((b) => b.textContent === label)
  await click(kind('Reports')); assert.deepEqual(titles(), ['Kept synthetic report'])
  await click(kind('Files')); assert.deepEqual(titles(), ['Project only'])
  await click(kind('Notes')); assert.deepEqual(titles().sort(), ['Beta created today', 'Project only'])
  assert.deepEqual(W.mutations, [])
})

test('search states are truthful while pending and on error', async () => {
  const h = await mount(mutableWorld(), { listOnly: true, props: { query: 'zebra', searchPending: true } })
  assert.match(q('.hn-list-status[role="status"]').textContent, /Searching…/)
  assert.match(q('.hn-list-empty').textContent, /Searching…/)
  assert.doesNotMatch(h.el.textContent, /No results/)
  await h.rerender({ searchPending: false, searchError: new Error('503: down') })
  assert.match(q('.hn-list-status[role="alert"]').textContent, /Search failed: 503: down\. Showing title and attachment-name matches only\./)
  assert.match(q('.hn-list-empty').textContent, /No title or attachment-name matches/)
  assert.doesNotMatch(q('.hn-list-empty').textContent, /^No results$/)
  await h.rerender({ query: 'alpha', searchError: null, searchPending: false, searchIds: [] })
  assert.deepEqual(titles(), ['Alpha revised today'])
  assert.ok(!q('.hn-list-status'), 'no stale search status')
})

test('Reports pseudo folder lists only kept reports and filters by agent', async () => {
  const extra = [{ id: 'r2', folder_id: 'proj', created_at: T - 60, updated_at: T - 60, phase: 'active', ref: {} }, { id: 'r3', folder_id: 'notes', created_at: T, updated_at: T, deleted_at: T, ref: {} }]
  const sums = { r2: { available: true, subject: 'Ops digest', sender_profile_name: 'Ops agent' }, r3: { available: true, subject: 'Trashed', sender_profile_name: 'Ops agent' } }
  const h = await mount(mutableWorld(), { listOnly: true, props: (ns) => ({ folderId: '__reports__', reports: reportsProp(ns, extra, sums) }) })
  assert.match(h.el.textContent, /Reports/)
  assert.deepEqual(titles(), ['Ops digest', 'Kept synthetic report'])
  assert.ok(!button('Select'), 'no bulk selection for reports')
  const agent = q('select[aria-label="Agent filter"]')
  assert.deepEqual([...agent.options].map((o) => o.textContent), ['All agents', 'Demo sender', 'Ops agent'])
  await select(agent, 'Ops agent')
  assert.deepEqual(titles(), ['Ops digest'])
  assert.match(q('.hn-foot').textContent, /1 Report/)
})

test('two queued saves preserve the backup and trigger the new bulk skip',async()=>{
 const W=mutableWorld(),orig=W.rest,requests=[];let firstDone,secondDone;
 const firstGate=new Promise(r=>firstDone=r),secondGate=new Promise(r=>secondDone=r)
 W.rest=async(p,o)=>{if(p==='/notes/a' && o?.body?.html){requests.push(o.body.html);if(requests.length===1){await firstGate}else{await secondGate;throw Error('offline')}}return orig(p,o)}
 const {ns}=await mount(W);await click(row('Alpha revised today'));const e=q('.hn-editor');e.focus();const draft=()=>ns.readBackup(localStorage,'a')?.html??null
 for(const text of ['first','latest']){e.innerHTML='<h1>Alpha revised today</h1><div>'+text+'</div>';await React.act(async()=>e.dispatchEvent(new Event('input',{bubbles:true})));await React.act(async()=>e.dispatchEvent(new KeyboardEvent('keydown',{key:'s',ctrlKey:true,bubbles:true,cancelable:true})));await tick()}
 assert.match(draft(),/latest/);assert.equal(requests.length,1);console.log('BEFORE',draft());await click(row('Beta created today'));await React.act(async()=>firstDone());await tick(70);assert.equal(requests.length,2);console.log('AFTER A',draft());await React.act(async()=>secondDone());await tick();console.log('AFTER B',draft(),W.data.notes.find(n=>n.id==='a').html,W.mutations.map(m=>m.method));
 await click(button('Select'));await click(row('Alpha revised today'));await click(button('Move selected notes to Recently Deleted'));await click(button('Move to Recently Deleted'));await tick(60);console.log('BULK',JSON.stringify(W.mutations.map(m=>[m.method,m.path])),q('.hn-list-status')?.textContent);assert.ok(!W.mutations.some(m=>m.method==='DELETE'&&m.path==='/notes/a'));assert.match(draft(),/latest/)
})
