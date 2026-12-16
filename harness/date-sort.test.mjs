// Actual plugin component + real React/React Query/jsdom; only SDK/network/storage/clock are boundaries.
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
async function load(world = createWorld()) {
  const sdk = {
    ...rq, ROUTES_AREA: 'routes', SIDEBAR_NAV_AREA: 'nav', PALETTE_AREA: 'palette',
    host: { state: { profile: { get: () => 'synthetic', listen: () => () => {} } }, notify: (n) => world.notices.push(n), navigate() {} },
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
async function mount(world = createWorld(), { listOnly = false, props = {} } = {}) {
  const ns = await load(world), regs = []
  ns.default.register({ register: (r) => regs.push(r), rest: world.rest, storage: world.storage })
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
  const el = document.createElement('div'); document.body.append(el)
  const root = client.createRoot(el)
  const render = () => listOnly ? React.createElement(ns.NoteList, { state: world.data, folderId: '__all__', query: '', onSelectNote() {}, onNewNote() {}, setQuery() {}, ...props }) : regs.find((r) => r.id === 'route').render()
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, render())) })
  await tick()
  const h = { ns, world, root, el, qc, async unmount() { await React.act(async () => root.unmount()); qc.clear(); el.remove() } }
  mounted.push(h)
  return h
}
test.afterEach(async () => { while (mounted.length) { const h = mounted.pop(); if (h.el.isConnected) await h.unmount() } })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
function sortSelect() { return qa('label').find((l) => l.firstChild?.textContent.trim() === 'Sort by')?.querySelector('select') }
const titles = () => qa('.hn-root > .hn-col .hn-row-title').map((e) => e.textContent.trim())
const headings = () => qa('.hn-root > .hn-col .hn-section').map((e) => e.textContent)
const row = (title) => qa('.hn-row').find((e) => e.querySelector('.hn-row-title')?.textContent.trim() === title)
const date = (title) => row(title).querySelector('.hn-row-meta span').textContent
async function select(el, value) { assert.ok(el); await React.act(async () => { el.value = value; el.dispatchEvent(new window.Event('change', { bubbles: true })) }); await tick() }
async function input(el, value) { assert.ok(el); await React.act(async () => { Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(el, value); el.dispatchEvent(new window.Event('input', { bubbles: true })) }); await tick() }
async function click(el) { assert.ok(el); await React.act(async () => el.click()); await tick() }
const modified = ['Pinned older creation', 'Pinned newer creation', 'Alpha revised today', 'Kept synthetic report', 'Beta created today', 'Project only']
const created = ['Pinned newer creation', 'Pinned older creation', 'Beta created today', 'Kept synthetic report', 'Project only', 'Alpha revised today']

test('groupNotes preserves clock argument, newest-first pin order, ties, immutability and invalid-mode fallback', async () => {
  const ns = await load(), W = createWorld()
  const refs = ns.refRows(W.data.report_refs, { r1: { available: true, subject: 'Kept synthetic report', accepted_at: '1800000000000000000' } })
  const notes = W.data.notes.filter((n) => !n.deleted_at).concat(refs)
  notes.forEach(Object.freeze); Object.freeze(notes)
  const shape = (g) => JSON.parse(JSON.stringify(g.map((x) => [x.name, x.notes.map((n) => n.id)])))
  assert.deepEqual(shape(ns.groupNotes(notes, NOW)), [['Pinned', ['p1', 'p2']], ['Today', ['a', 'r1', 'b']], ['Previous 7 Days', ['c']]])
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'created')), [['Pinned', ['p2', 'p1']], ['Today', ['b']], ['Yesterday', ['r1']], ['Previous 7 Days', ['c']], ['October', ['a']]])
  assert.deepEqual(shape(ns.groupNotes(notes, NOW, 'title')), shape(ns.groupNotes(notes, NOW)))
  const tied = Object.freeze([Object.freeze({ id: 'x', updated_at: 10, created_at: 10 }), Object.freeze({ id: 'y', updated_at: 10, created_at: 10 })])
  assert.deepEqual(JSON.parse(JSON.stringify(ns.groupNotes(tied, NOW, 'created').flatMap((g) => g.notes.map((n) => n.id)))), ['x', 'y'])
  assert.equal(ns.groupNotes([W.data.notes.find((n) => n.id === 'd')], NOW, 'created')[0].name, 'Yesterday', 'deleted pin is not promoted')
  assert.equal(ns.groupNotes([{ id: 'missing' }], NOW, 'created')[0].name, '1969', 'zero epoch in America/New_York')
  assert.deepEqual(notes.map((n) => n.id), ['p1', 'p2', 'a', 'b', 'c', 'r1'])
})

test('native Sort by changes real page order, groups and note/report dates without data or backend mutations', async () => {
  const W = createWorld(), before = JSON.stringify(W.data)
  await mount(W)
  assert.deepEqual([...sortSelect().options].map((o) => o.textContent), ['Date modified', 'Date created'])
  assert.equal(sortSelect().value, 'modified')
  assert.deepEqual(titles(), modified)
  assert.deepEqual(headings(), ['Pinned', 'Today', 'Previous 7 Days'])
  assert.equal(date('Alpha revised today'), '11:55 AM')
  assert.equal(date('Kept synthetic report'), '11:00 AM')
  await select(sortSelect(), 'created')
  assert.deepEqual(titles(), created)
  assert.deepEqual(headings(), ['Pinned', 'Today', 'Yesterday', 'Previous 7 Days', 'October'])
  assert.equal(date('Alpha revised today'), '10/22/26')
  assert.equal(date('Kept synthetic report'), 'Yesterday', 'membership date, not future delivery date')
  assert.equal(date('Beta created today'), '10:00 AM')
  await select(sortSelect(), 'modified')
  assert.deepEqual(titles(), modified)
  assert.equal(date('Kept synthetic report'), '11:00 AM')
  assert.equal(JSON.stringify(W.data), before)
  assert.deepEqual(W.writes, [])
  assert.ok(W.prefWrites.some(([k, v]) => k === SORT_KEY && v === 'created'))
})

test('choice persists across actual component remount and a fresh plugin instance', async () => {
  const W = createWorld(), h = await mount(W)
  await select(sortSelect(), 'created')
  await h.unmount()
  await mount(W)
  assert.equal(sortSelect().value, 'created')
  assert.deepEqual(titles(), created)
  assert.deepEqual(W.writes, [])
})

for (const mode of ['invalid', 'missing', 'throw-get', 'throw-set']) test(`safe sort preference handles ${mode} storage`, async () => {
  const W = createWorld()
  if (mode === 'invalid') W.store.set(SORT_KEY, { created: true })
  if (mode === 'missing') W.storage = undefined
  if (mode === 'throw-get') { const get = W.storage.get; W.storage.get = (k, f) => { if (k === SORT_KEY) throw new Error('blocked'); return get(k, f) } }
  if (mode === 'throw-set') { const set = W.storage.set; W.storage.set = (k, v) => { if (k === SORT_KEY) throw new Error('full'); return set(k, v) } }
  await mount(W, { listOnly: true })
  assert.equal(sortSelect().value, 'modified')
  await select(sortSelect(), 'created')
  assert.equal(sortSelect().value, 'created')
  assert.equal(qa('.hn-row-title')[0].textContent, 'Pinned newer creation')
  assert.deepEqual(W.writes, [])
})

test('sorting preserves selected note, mounted real editor and in-DOM draft without writing', async () => {
  const W = createWorld(); await mount(W)
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor')
  assert.ok(editor); assert.match(editor.textContent, /Editor content stays mounted/)
  editor.innerHTML += '<div>Unsaved DOM witness</div>'
  const snapshot = editor.innerHTML
  await select(sortSelect(), 'created')
  assert.strictEqual(q('.hn-editor'), editor)
  assert.equal(editor.innerHTML, snapshot)
  assert.ok(row('Alpha revised today').classList.contains('is-active'))
  assert.deepEqual(W.writes, [])
})

test('sorting preserves real report annotation input and selected report', async () => {
  const W = createWorld(); await mount(W)
  await click(row('Kept synthetic report'))
  const area = q('textarea[aria-label="My annotation"]') || q('textarea')
  assert.ok(area)
  await React.act(async () => { Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(area, 'Unsaved report annotation'); area.dispatchEvent(new window.Event('input', { bubbles: true })) })
  await select(sortSelect(), 'created')
  assert.strictEqual(q('textarea'), area)
  assert.equal(area.value, 'Unsaved report annotation')
  assert.ok(row('Kept synthetic report').classList.contains('is-active'))
  assert.deepEqual(W.writes, [])
})

test('search, folder and typed report filters remain authoritative when sort changes', async () => {
  const W = createWorld(); await mount(W)
  await click(qa('.hn-folder').find((e) => e.textContent.includes('Project') && !e.textContent.includes('Demo')))
  assert.deepEqual(titles(), ['Project only'])
  await select(sortSelect(), 'created'); assert.deepEqual(titles(), ['Project only'])
  await input(q('input[placeholder="Search"]'), 'Alpha'); await tick(350); await tick()
  assert.deepEqual(titles(), ['Kept synthetic report', 'Alpha revised today'])
  await select(sortSelect(), 'modified')
  assert.deepEqual(titles(), ['Alpha revised today', 'Kept synthetic report'])
  assert.equal(q('input[placeholder="Search"]').value, 'Alpha')
  await select(q('select[aria-label="Folder filter"]'), 'proj'); await tick(50)
  assert.deepEqual(titles(), [])
  await select(sortSelect(), 'created')
  assert.equal(q('select[aria-label="Folder filter"]').value, 'proj')
  assert.deepEqual(titles(), [])
  await select(q('select[aria-label="Folder filter"]'), 'notes')
  await input(q('input[aria-label="Report sender filter"]'), 'Demo sender'); await tick(50)
  assert.deepEqual(titles(), ['Kept synthetic report'], 'sender filter must not union client title hits')
  await select(sortSelect(), 'modified')
  assert.deepEqual(titles(), ['Kept synthetic report'])
  assert.equal(q('input[aria-label="Report sender filter"]').value, 'Demo sender')
  assert.deepEqual(W.writes, [])
})

test('tag/smart/trash/empty views sort locally; attachment browser hides select but attachment search retains it', async () => {
  for (const folderId of ['tag:project', 'smart:demo', '__trash__', 'absent', '__attachments__']) {
    const W = createWorld(), h = await mount(W, { listOnly: true, props: { folderId } })
    if (folderId === '__attachments__') assert.equal(sortSelect(), undefined)
    else {
      assert.ok(sortSelect()); await select(sortSelect(), 'created')
      const text = qa('.hn-row-title').map((e) => e.textContent.trim())
      if (folderId === 'tag:project') assert.deepEqual(text, ['Project only'])
      if (folderId === 'smart:demo') assert.deepEqual(text, ['Pinned newer creation', 'Pinned older creation', 'Beta created today', 'Alpha revised today'])
      if (folderId === '__trash__') { assert.deepEqual(text, ['Deleted pinned note']); assert.equal(q('.hn-section').textContent, 'Yesterday') }
      if (folderId === 'absent') assert.match(h.el.textContent, /No Notes/)
    }
    assert.deepEqual(W.writes, []); await h.unmount()
  }
  await mount(createWorld(), { listOnly: true, props: { folderId: '__attachments__', query: 'Alpha', searchIds: ['a'] } })
  assert.ok(sortSelect())
  assert.deepEqual(qa('.hn-row-title').map((e) => e.textContent.trim()), ['Alpha revised today'])
})
