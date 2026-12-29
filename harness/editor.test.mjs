// Editor lane: actual plugin route + real React/React Query/jsdom. Only SDK/network/storage/clock/layout are boundaries.
import test from 'node:test'
import assert from 'node:assert/strict'
import vm from 'node:vm'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { createWorld, NOW } from './fixtures.mjs'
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
const observers = []
class FakeResizeObserver { constructor(cb) { this.cb = cb; this.els = []; observers.push(this) } observe(el) { this.els.push(el) } unobserve() {} disconnect() { this.els = [] } }
class FakeHighlight { constructor(...ranges) { this.ranges = ranges } }
async function load(world, extra = {}) {
  const sdk = {
    ...rq, ROUTES_AREA: 'routes', SIDEBAR_NAV_AREA: 'nav', PALETTE_AREA: 'palette',
    host: { state: { profile: { get: () => 'synthetic', listen: () => () => {} } }, notify: (n) => world.notices.push(n), navigate() {} },
    Button: ({ children, ...p }) => jsxrt.jsx('button', { ...p, children }),
    Codicon: () => null, GlyphSpinner: () => jsxrt.jsx('span', { children: 'Loading' }),
    ErrorState: ({ title, description }) => jsxrt.jsxs('div', { role: 'alert', children: [title, description] })
  }
  const context = vm.createContext({ console, Date: FixedDate, Set, Map, Object, Array, String, Math, JSON, Promise, setTimeout, clearTimeout, setInterval, clearInterval, TextEncoder, TextDecoder, btoa, atob, Uint8Array, crypto: globalThis.crypto, Error, Number, URL, Blob, window, document, navigator, HTMLElement, Node, DOMParser, localStorage, requestAnimationFrame, cancelAnimationFrame, getComputedStyle, AbortController, ResizeObserver: FakeResizeObserver, ...extra })
  const mod = new vm.SourceTextModule(src, { context })
  await mod.link(async (spec) => {
    const values = spec === '@hermes/plugin-sdk' ? sdk : spec === 'react' ? React : jsxrt
    return new vm.SyntheticModule(Object.keys(values), function () { for (const [k, v] of Object.entries(values)) this.setExport(k, v) }, { context })
  })
  await mod.evaluate()
  return mod.namespace
}
function saving(W) {
  const base = W.rest
  W.puts = []
  W.rest = async (path, options = {}) => {
    const n = W.data.notes.find((x) => path === `/notes/${x.id}`)
    if (n && options.method === 'PUT') { W.puts.push(JSON.parse(JSON.stringify(options.body))); Object.assign(n, options.body, { rev: n.rev + 1 }); return JSON.parse(JSON.stringify(n)) }
    return base(path, options)
  }
  return W
}
async function mount(W = createWorld(), extra) {
  const ns = await load(W, extra), regs = []
  ns.default.register({ register: (r) => regs.push(r), rest: (...a) => W.rest(...a), storage: W.storage })
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
  const el = document.createElement('div'); document.body.append(el)
  const root = client.createRoot(el)
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, regs.find((r) => r.id === 'route').render())) })
  await tick()
  const h = { ns, W, el, async unmount() { await React.act(async () => root.unmount()); qc.clear(); el.remove() } }
  mounted.push(h)
  return h
}
test.afterEach(async () => { observers.length = 0; delete document.execCommand; while (mounted.length) { const h = mounted.pop(); if (h.el.isConnected) await h.unmount() } localStorage.clear() })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
const row = (title) => qa('.hn-row').find((e) => e.querySelector('.hn-row-title')?.textContent.trim() === title)
const BOLD = process.platform === 'darwin' ? 'Bold (⌘B)' : 'Bold (Ctrl+B)'
const btn = (label, scope = document) => [...scope.querySelectorAll('button')].find((b) => b.getAttribute('aria-label') === label || b.textContent.trim() === label)
async function click(el) { assert.ok(el, 'element exists'); await React.act(async () => el.click()); await tick() }
async function key(el, init) { let ok; await React.act(async () => { ok = el.dispatchEvent(new window.KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })) }); await tick(); return ok }
async function fire(el, type) { await React.act(async () => el.dispatchEvent(new window.MouseEvent(type, { bubbles: true, cancelable: true }))); await tick() }
async function typeInto(el, value) { await React.act(async () => { Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(el, value); el.dispatchEvent(new window.Event('input', { bubbles: true })) }); await tick() }
function selectText(node, start, end) { const r = document.createRange(); r.setStart(node, start); r.setEnd(node, end); const s = window.getSelection(); s.removeAllRanges(); s.addRange(r) }
function caret(node, offset) { selectText(node, offset, offset) }
function textNode(root, needle) { const w = document.createTreeWalker(root, 4); for (let n = w.nextNode(); n; n = w.nextNode()) if (n.data.includes(needle)) return n; return null }
async function openNote(W, title = 'Alpha revised today') { const h = await mount(W); await click(row(title)); await tick(); return { h, editor: q('.hn-editor'), toolbar: q('.hn-ed-toolbar') } }
const visibleIds = () => qa('.hn-ed-toolbar [data-tb]').map((b) => b.getAttribute('data-tb'))

test('toolbarLayout keeps priority items, overflows the rest and never exceeds the measured width', async () => {
  const ns = await load(createWorld())
  const all = ns.toolbarLayout(0)
  assert.equal(all.overflow.length, 0, 'unmeasured toolbar shows everything (no hidden commands)')
  const wide = ns.toolbarLayout(1200)
  assert.equal(wide.overflow.length, 0)
  for (const w of [355, 520, 748, 900]) {
    const l = ns.toolbarLayout(w)
    assert.ok(l.used <= w, `width ${w} used ${l.used}`)
    assert.deepEqual([...l.visible, ...l.overflow].sort(), [...all.visible].sort(), 'every command stays reachable')
    for (const id of ['format', 'bold', 'italic', 'checklist']) assert.ok(l.visible.includes(id), `${id} visible at ${w}`)
  }
  assert.ok(ns.toolbarLayout(355).overflow.includes('table'))
  assert.ok(ns.toolbarLayout(355).overflow.length > ns.toolbarLayout(748).overflow.length)
})

test('narrow toolbar moves commands into a labelled More menu; Ask AI stays a labelled button opening the consent panel', async () => {
  const W = createWorld(); const { toolbar } = await openNote(W)
  assert.ok(toolbar, 'editor toolbar rendered')
  const ro = observers.find((o) => o.els.includes(toolbar)); assert.ok(ro, 'toolbar is measured')
  await React.act(async () => ro.cb([{ target: toolbar, contentRect: { width: 355 } }])); await tick()
  const narrow = visibleIds()
  assert.ok(!narrow.includes('table') && narrow.includes('bold'), narrow.join())
  for (const b of qa('.hn-ed-toolbar button')) assert.ok((b.getAttribute('aria-label') || b.textContent).trim(), 'every toolbar button has an accessible name')
  const more = btn('More', toolbar); assert.equal(more.getAttribute('aria-expanded'), 'false')
  await click(more)
  assert.equal(more.getAttribute('aria-expanded'), 'true')
  const menu = q('.hn-more'); assert.ok(menu)
  assert.ok(btn('Table', menu), 'overflowed command listed by name')
  assert.ok(menu.querySelector('select[aria-label="Move to folder"]') || narrow.includes('folder'))
  assert.ok(await key(menu, { key: 'Escape' }) === false); assert.equal(q('.hn-more'), null, 'Esc closes More')
  await React.act(async () => ro.cb([{ target: toolbar, contentRect: { width: 1100 } }])); await tick()
  assert.ok(visibleIds().includes('table'))
  const ask = btn('Ask AI', toolbar)
  assert.ok(ask, 'Ask AI button present'); assert.match(ask.textContent, /Ask AI/)
  assert.ok(ask.hasAttribute('data-hn-ask-ai'))
  assert.equal(qa('.hn-ed-toolbar button').filter((b) => /New Session with This Note/.test(b.title)).length, 0)
  await click(ask); await tick(50)
  assert.ok(q('.hn-detail [role="dialog"]'), 'Ask AI opens a preview, not a session')
  assert.equal(W.notices.length, 0)
  assert.deepEqual(W.writes, [])
})

test('keyboard-activated toolbar buttons restore the editor selection before formatting', async () => {
  const W = createWorld(); const { editor, toolbar } = await openNote(W)
  const calls = []
  document.execCommand = (cmd, ui, value) => { calls.push([cmd, String(window.getSelection())]); return true }
  const t = textNode(editor, 'Editor content'); selectText(t, 0, 6)
  await fire(editor, 'mouseup')
  const bold = btn(BOLD, toolbar); bold.focus()
  window.getSelection().removeAllRanges()
  await click(bold) // keyboard Enter/Space on a native button dispatches click
  assert.deepEqual(calls.at(-1), ['bold', 'Editor'])
  assert.equal(q('.hn-sync').textContent, 'Unsaved changes')
})

test('floating formatting bar follows a real text selection and hides on collapse or Escape', async () => {
  const W = createWorld(); const { editor } = await openNote(W)
  const calls = []; document.execCommand = (cmd) => { calls.push(cmd); return true }
  const t = textNode(editor, 'Editor content'); selectText(t, 0, 6)
  await fire(editor, 'mouseup')
  const bar = q('.hn-float'); assert.ok(bar, 'floating bar shown')
  await click(btn('Italic', bar)); assert.deepEqual(calls, ['italic'])
  caret(t, 2); await fire(editor, 'mouseup'); assert.equal(q('.hn-float'), null)
  selectText(t, 0, 6); await fire(editor, 'mouseup'); assert.ok(q('.hn-float'))
  await key(editor, { key: 'Escape' }); assert.equal(q('.hn-float'), null)
})

test('view preferences change size, spacing and reading width without touching note content', async () => {
  const W = createWorld(); const { editor, toolbar } = await openNote(W)
  const before = editor.innerHTML
  assert.equal(editor.getAttribute('data-size'), null)
  await click(btn('More', toolbar)); await click(btn('Larger text', q('.hn-more')))
  assert.equal(editor.getAttribute('data-size'), 'l')
  await click(btn('Relaxed', q('.hn-more'))); await click(btn('Readable width', q('.hn-more')))
  assert.equal(editor.getAttribute('data-spacing'), 'relaxed'); assert.equal(editor.getAttribute('data-width'), 'readable')
  assert.equal(btn('Relaxed', q('.hn-more')).getAttribute('aria-pressed'), 'true')
  assert.ok(await key(editor, { key: '≠', code: 'Equal', metaKey: true, altKey: true }) === false, 'scoped size shortcut handled')
  assert.equal(editor.getAttribute('data-size'), 'xl')
  assert.ok(await key(editor, { key: '=', code: 'Equal', metaKey: true }), 'plain Cmd+= (app zoom) is not intercepted')
  assert.ok(await key(document.body, { key: '–', code: 'Minus', metaKey: true, altKey: true }), 'outside the note nothing is intercepted')
  await key(editor, { key: 'º', code: 'Digit0', ctrlKey: true, altKey: true }); assert.equal(editor.getAttribute('data-size'), null)
  assert.equal(editor.innerHTML, before); assert.deepEqual(W.writes, [])
  assert.deepEqual(JSON.parse(JSON.stringify(W.prefWrites.at(-1))), ['editor-view', { size: 'm', spacing: 'relaxed', width: 'readable', checkedLast: false }])
})

test('counts and Note Info come from the open note; noteCounts is pure', async () => {
  const W = createWorld(); W.data.notes.find((n) => n.id === 'a').html = '<h1>Alpha revised today</h1><ul class="hn-checklist"><li data-checked="true">One done</li><li data-checked="false">Two open</li></ul>'
  const { toolbar } = await openNote(W)
  const ns = mounted[0].ns
  assert.deepEqual(JSON.parse(JSON.stringify(ns.noteCounts('<h1>Hi there</h1><div>It’s a test</div>'))), { words: 5, characters: 19, readingMinutes: 1, checklist: { done: 0, total: 0 } })
  assert.match(q('.hn-date').textContent, /7 words/)
  await click(btn('More', toolbar)); await click(btn('Note Info…', q('.hn-more')))
  const info = q('.hn-info'); assert.ok(info)
  assert.match(info.textContent, /Words7/); assert.match(info.textContent, /Checklist1 of 2 done/); assert.match(info.textContent, /FolderNotes/)
  await key(info, { key: 'Escape' }); assert.equal(q('.hn-info'), null)
})

test('save feedback is truthful and Cmd/Ctrl+S inside the note saves immediately', async () => {
  const W = saving(createWorld()); const { editor } = await openNote(W)
  editor.insertAdjacentHTML('beforeend', '<div>Typed line</div>')
  await React.act(async () => editor.dispatchEvent(new window.Event('input', { bubbles: true }))); await tick()
  assert.equal(q('.hn-sync').textContent, 'Unsaved changes')
  assert.equal(await key(editor, { key: 's', code: 'KeyS', metaKey: true }), false)
  await tick(50)
  assert.equal(W.puts.length, 1); assert.match(W.puts[0].html, /Typed line/)
  assert.equal(q('.hn-sync').textContent, 'Saved')
  await tick(700); assert.equal(W.puts.length, 1, 'debounce does not double-save')
})

test('checklist Enter continues with an unchecked item, empty item exits, Shift+Cmd+U toggles, completed-last is opt-in', async () => {
  const W = createWorld(); W.data.notes.find((n) => n.id === 'a').html = '<h1>Alpha revised today</h1><ul class="hn-checklist"><li data-checked="true">Done item</li><li data-checked="false">Open item</li></ul>'
  const { editor, toolbar } = await openNote(W)
  const ul = () => editor.querySelector('ul.hn-checklist')
  const items = () => [...editor.querySelectorAll('ul.hn-checklist > li')].map((li) => [li.textContent, li.getAttribute('data-checked')])
  const done = textNode(editor, 'Done item'); caret(done, 4)
  assert.equal(await key(editor, { key: 'Enter' }), false)
  assert.deepEqual(items(), [['Done', 'true'], [' item', 'false'], ['Open item', 'false']])
  const fresh = ul().children[1]
  assert.ok(fresh.contains(window.getSelection().anchorNode) || window.getSelection().anchorNode === fresh, 'caret moved to new item')
  caret(textNode(editor, ' item'), 5); await key(editor, { key: 'Enter' })
  assert.equal(items()[2][0], '', 'empty item created')
  await key(editor, { key: 'Enter' })
  assert.deepEqual(items(), [['Done', 'true'], [' item', 'false'], ['Open item', 'false']], 'Enter on empty item exits without losing items')
  const lists = editor.querySelectorAll('ul.hn-checklist'); assert.equal(lists.length, 2, 'list split around the new body line')
  assert.equal(lists[0].nextElementSibling.tagName, 'DIV')
  caret(textNode(editor, 'Done'), 1); await key(editor, { key: 'u', code: 'KeyU', metaKey: true, shiftKey: true })
  assert.deepEqual(items()[0], ['Done', 'false'])
  // default: checking does not reorder
  const first = () => editor.querySelector('ul.hn-checklist > li')
  await React.act(async () => first().dispatchEvent(new window.MouseEvent('click', { bubbles: true, clientX: 1 }))); await tick()
  assert.deepEqual(items()[0], ['Done', 'true'])
  await React.act(async () => first().dispatchEvent(new window.MouseEvent('click', { bubbles: true, clientX: 1 }))); await tick()
  await click(btn('More', toolbar)); await click(btn('Move checked items to bottom', q('.hn-more')))
  await React.act(async () => first().dispatchEvent(new window.MouseEvent('click', { bubbles: true, clientX: 1 }))); await tick()
  assert.deepEqual(items().slice(0, 2), [[' item', 'false'], ['Done', 'true']], 'checked item moved after unchecked ones')
})

test('Cmd/Ctrl+F finds inside the note without mutating it; Esc closes without leaking; Shift variant is left to the page', async () => {
  const W = createWorld(); W.data.notes.find((n) => n.id === 'a').html = '<h1>Alpha revised today</h1><div>Edi<b>tor</b> content here.</div><div>Second editor line</div>'
  const reg = new Map(); const { editor } = await openNote(W, 'Alpha revised today')
  const ns = mounted[0].ns
  assert.equal(ns.findTextRanges(editor, 'EDITOR').length, 2, 'matches span inline element boundaries')
  assert.equal(ns.findTextRanges(editor, '').length, 0)
  const before = editor.innerHTML
  assert.equal(await key(editor, { key: 'f', code: 'KeyF', metaKey: true, shiftKey: true }), false)
  await tick(60)
  assert.ok(document.activeElement === q('.hn-search'))
  editor.focus()
  assert.equal(q('.hn-find'), null)
  assert.equal(await key(editor, { key: 'f', code: 'KeyF', metaKey: true }), false)
  const input = q('.hn-find input'); assert.ok(input); assert.ok(document.activeElement === input)
  await typeInto(input, 'editor')
  assert.match(q('.hn-find').textContent, /1 of 2/)
  await key(input, { key: 'Enter' }); assert.match(q('.hn-find').textContent, /2 of 2/)
  await key(input, { key: 'Enter', shiftKey: true }); assert.match(q('.hn-find').textContent, /1 of 2/)
  await typeInto(input, 'zzz'); assert.match(q('.hn-find').textContent, /No matches/)
  await typeInto(input, 'second')
  let leaked = 0; const spy = (e) => { if (e.key === 'Escape') leaked++ }
  document.addEventListener('keydown', spy)
  await key(input, { key: 'Escape' })
  document.removeEventListener('keydown', spy)
  assert.equal(leaked, 0, 'Esc consumed by find bar')
  assert.equal(q('.hn-find'), null)
  assert.equal(String(window.getSelection()), 'Second', 'closing selects the current match')
  assert.equal(editor.innerHTML, before, 'find never edits note HTML')
  assert.deepEqual(W.writes, []); void reg
})

test('find uses the CSS Highlight API when present instead of moving the selection', async () => {
  const highlights = new Map()
  const W = createWorld(); const h = await mount(W, { CSS: { highlights }, Highlight: FakeHighlight }); await click(row('Alpha revised today'))
  const editor = q('.hn-editor')
  await key(editor, { key: 'f', code: 'KeyF', ctrlKey: true })
  await typeInto(q('.hn-find input'), 'content')
  assert.equal(highlights.get('hn-find')?.ranges.length, 1)
  assert.equal(highlights.get('hn-find-current')?.ranges.length, 1)
  await click(btn('Close find', q('.hn-find')))
  assert.equal(highlights.has('hn-find'), false, 'highlights cleared on close'); void h
})

test('read-only (Recently Deleted) note disables formatting and the floating bar', async () => {
  const W = createWorld(); const d = W.data.notes.find((n) => n.id === 'd'); d.deleted_at = NOW / 1000
  const h = await mount(W); await click(qa('.hn-folder').find((f) => /Recently Deleted/.test(f.textContent))); await click(row('Deleted pinned note'))
  const editor = q('.hn-editor'), toolbar = q('.hn-ed-toolbar')
  assert.ok(btn(BOLD, toolbar).disabled)
  assert.ok(btn('Ask AI', toolbar).disabled)
  selectText(textNode(editor, 'Editor content'), 0, 6); await fire(editor, 'mouseup')
  assert.equal(q('.hn-float'), null); void h
})
