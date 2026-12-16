// Layout lane: actual NotesPage root (real React/React Query/jsdom). Only SDK/network/storage/clock are boundaries.
// jsdom has no layout engine: widths are asserted through the inline CSS variables, pref writes and
// the stylesheet text; real rendering at 375/768/1024/1440 is checked by harness/layout-browser.mjs.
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
async function load(world) {
  const sdk = {
    ...rq, ROUTES_AREA: 'routes', SIDEBAR_NAV_AREA: 'nav', PALETTE_AREA: 'palette',
    host: { state: { profile: { get: () => 'synthetic', listen: () => () => {} } }, notify: (n) => world.notices.push(n), navigate() {} },
    Button: ({ children, ...p }) => jsxrt.jsx('button', { ...p, children }),
    Codicon: () => null, GlyphSpinner: () => jsxrt.jsx('span', { children: 'Loading' }),
    ErrorState: ({ title, description }) => jsxrt.jsxs('div', { role: 'alert', children: [title, description] })
  }
  const context = vm.createContext({ console, Date: FixedDate, Set, Map, Object, Array, String, Math, JSON, Promise, setTimeout, clearTimeout, setInterval, clearInterval, TextEncoder, TextDecoder, btoa, atob, Uint8Array, crypto: globalThis.crypto, Error, Number, URL, Blob, window, document, navigator, HTMLElement, Node, DOMParser, localStorage, requestAnimationFrame, cancelAnimationFrame, getComputedStyle, AbortController })
  const mod = new vm.SourceTextModule(src, { context })
  await mod.link(async (spec) => {
    const values = spec === '@hermes/plugin-sdk' ? sdk : spec === 'react' ? React : jsxrt
    return new vm.SyntheticModule(Object.keys(values), function () { for (const [k, v] of Object.entries(values)) this.setExport(k, v) }, { context })
  })
  await mod.evaluate()
  return mod.namespace
}
async function mount(world = createWorld()) {
  const ns = await load(world), regs = []
  ns.default.register({ register: (r) => regs.push(r), rest: world.rest, storage: world.storage })
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
  const el = document.createElement('div'); document.body.append(el)
  const root = client.createRoot(el)
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, regs.find((r) => r.id === 'route').render())) })
  await tick()
  const h = { ns, world, el, async unmount() { await React.act(async () => root.unmount()); qc.clear(); el.remove() } }
  mounted.push(h)
  return h
}
test.afterEach(async () => { while (mounted.length) { const h = mounted.pop(); if (h.el.isConnected) await h.unmount() } })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
const rootEl = () => q('.hn-root')
const cls = (name) => rootEl().classList.contains(name)
const row = (title) => qa('.hn-row').find((e) => e.querySelector('.hn-row-title')?.textContent.trim() === title)
const sep = (label) => q(`[role="separator"][aria-label="${label}"]`)
const btn = (label) => qa('button').find((b) => b.getAttribute('aria-label') === label || b.textContent.trim() === label)
const cols = () => [...rootEl().children].filter((c) => c.classList.contains('hn-col'))
async function click(el) { assert.ok(el); await React.act(async () => el.click()); await tick() }
async function dblclick(el) {
  assert.ok(el)
  // Same order as a browser: click, click, dblclick (each its own task).
  await React.act(async () => el.click()); await React.act(async () => el.click())
  await React.act(async () => { el.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true, cancelable: true, detail: 2 })) })
  await tick()
}
async function key(el, init) {
  assert.ok(el)
  let ev
  await React.act(async () => { ev = new window.KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init }); el.dispatchEvent(ev) })
  await tick()
  return ev
}
async function pointer(el, type, clientX) { await React.act(async () => { el.dispatchEvent(new window.MouseEvent(type, { bubbles: true, cancelable: true, button: 0, clientX })) }) }
const prefWrites = (W, k) => W.prefWrites.filter(([key]) => key === k)
const CMD_BACKSLASH = { key: '\\', code: 'Backslash', metaKey: true }
const CMD_SHIFT_BACKSLASH = { key: '|', code: 'Backslash', metaKey: true, shiftKey: true }
const css = () => document.getElementById('hermes-notes-style').textContent

test('pure helpers: pane width limits, visible cap and root shortcut mapping (Cmd and Ctrl)', async () => {
  const W = createWorld(), ns = await load(W)
  assert.equal(ns.paneWidth('side', 250), 250)
  assert.equal(ns.paneWidth('side', 10), 140)
  assert.equal(ns.paneWidth('list', 9999), 520)
  for (const bad of [null, undefined, '250', NaN, Infinity, {}]) assert.equal(ns.paneWidth('side', bad), null)
  assert.equal(ns.paneWidth('nope', 200), null)
  assert.equal(ns.capPaneWidth('side', 360, 1024), 256, '25% of the page')
  assert.equal(ns.capPaneWidth('list', 520, 768), 268, '35% of the page')
  assert.equal(ns.capPaneWidth('side', 360, 400), 140, 'never below min')
  assert.equal(ns.capPaneWidth('side', 300, 0), 300, 'unknown page width: limits only')
  const s = (init) => ns.layoutShortcut({ key: '', code: '', ...init })
  assert.equal(s(CMD_BACKSLASH), 'folders')
  assert.equal(s({ key: '\\', ctrlKey: true }), 'folders')
  assert.equal(s(CMD_SHIFT_BACKSLASH), 'focus')
  assert.equal(s({ key: '|', ctrlKey: true, shiftKey: true }), 'focus')
  assert.equal(s({ key: 'F', metaKey: true, shiftKey: true }), 'search')
  assert.equal(s({ key: 'f', ctrlKey: true, shiftKey: true }), 'search')
  assert.equal(s({ key: 'f', metaKey: true }), null, 'plain Cmd+F belongs to the editor find')
  assert.equal(s({ key: '\\' }), null)
  assert.equal(s({ key: '\\', metaKey: true, altKey: true }), null)
  assert.equal(s({ key: 'n', metaKey: true }), null, 'Cmd+N stays with the existing new-note handler')
})

test('accessible dividers and small controls render without new rows; stylesheet keeps the narrow back path', async () => {
  const W = createWorld(); await mount(W)
  const side = sep('Resize folders'), list = sep('Resize note list')
  assert.ok(side && list)
  for (const s of [side, list]) { assert.equal(s.tabIndex, 0); assert.equal(s.getAttribute('aria-orientation'), 'vertical'); assert.equal(s.closest('.hn-root'), rootEl()) }
  assert.deepEqual([side.getAttribute('aria-valuemin'), side.getAttribute('aria-valuemax'), side.getAttribute('aria-valuenow')], ['0', '360', '210'])
  assert.deepEqual([list.getAttribute('aria-valuemin'), list.getAttribute('aria-valuemax'), list.getAttribute('aria-valuenow')], ['200', '520', '290'])
  assert.equal(side.children.length, 0, 'separator children are presentational, so the buttons are siblings')
  const hide = btn('Hide folders')
  assert.ok(hide && hide.tagName === 'BUTTON' && hide.type === 'button'); assert.equal(hide.getAttribute('aria-expanded'), 'true')
  assert.equal(btn('Focus on note'), undefined, 'focus control only once a note or report is open')
  assert.equal(cols().length, 2, 'sidebar + list stay direct columns; dividers are overlays, not grid rows')
  assert.equal(rootEl().getAttribute('style'), null, 'no remembered width: stylesheet defaults apply')
  const text = css()
  assert.match(text, /@container hn-shell \(max-width: 680px\)\{[^}]*\.hn-root\{grid-template-columns:150px minmax\(0,1fr\)\}/)
  assert.match(text, /\.hn-root\.has-detail>\.hn-col\{display:none\}/)
  assert.match(text, /\.hn-root>\.hn-divider,\.hn-root>\.hn-focus-exit\{display:none\}/, 'no dividers at narrow widths')
  assert.match(text, /\.hn-root\.is-folders-collapsed:not\(\.has-detail\)>\.hn-col:not\(\.hn-col~\.hn-col\)\{display:flex\}/, 'folders reachable at narrow widths even when collapsed on desktop')
  assert.match(text, /@container hn-shell \(max-width: 900px\)\{\.hn-root\{--hn-side-d:170px;--hn-list-d:230px\}\}/, 'baseline 768 defaults kept')
  assert.match(text, /clamp\(140px,var\(--hn-side-w,var\(--hn-side-d\)\),25%\)/)
  assert.match(text, /clamp\(200px,var\(--hn-list-w,var\(--hn-list-d\)\),35%\)/)
  assert.deepEqual(W.writes, [])
})

test('keyboard resize: arrows/Shift/Home/End commit remembered widths that survive remount; invalid prefs are ignored', async () => {
  const W = createWorld(); const h = await mount(W)
  await key(sep('Resize folders'), { key: 'ArrowRight' })
  assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '226px')
  await key(sep('Resize folders'), { key: 'ArrowRight', shiftKey: true })
  assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '290px')
  assert.equal(sep('Resize folders').getAttribute('aria-valuenow'), '290')
  await key(sep('Resize folders'), { key: 'End' })
  assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '360px')
  await key(sep('Resize note list'), { key: 'Home' })
  assert.equal(rootEl().style.getPropertyValue('--hn-list-w'), '200px')
  await key(sep('Resize note list'), { key: 'ArrowLeft' })
  assert.equal(rootEl().style.getPropertyValue('--hn-list-w'), '200px', 'clamped to min')
  const unrelated = await key(sep('Resize note list'), { key: 'a' })
  assert.equal(unrelated.defaultPrevented, false)
  assert.deepEqual(prefWrites(W, 'layout-sidebar-width').map(([, v]) => v), [226, 290, 360])
  assert.equal(W.store.get('layout-list-width'), 200)
  await h.unmount(); const h2 = await mount(W)
  assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '360px')
  assert.equal(rootEl().style.getPropertyValue('--hn-list-w'), '200px')
  assert.equal(sep('Resize folders').getAttribute('aria-valuenow'), '360')
  // Double-click resets to the stylesheet default (pref cleared, not a fixed number).
  await React.act(async () => { sep('Resize folders').dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true })) }); await tick()
  assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '')
  assert.equal(W.store.get('layout-sidebar-width'), null)
  await h2.unmount()
  for (const [bad, getThrows] of [['wide', false], [-5, false], [{ px: 1 }, false], [null, true]]) {
    const B = createWorld()
    B.store.set('layout-sidebar-width', bad); B.store.set('layout-folders-collapsed', 'yes')
    if (getThrows) { const get = B.storage.get; B.storage.get = (k, f) => { if (String(k).startsWith('layout-')) throw new Error('blocked'); return get(k, f) } }
    const hb = await mount(B)
    if (bad === -5) assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '140px', 'out-of-range number clamps')
    else assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '')
    assert.ok(!cls('is-folders-collapsed'), 'only literal true collapses')
    await hb.unmount()
  }
  const T = createWorld(); const set = T.storage.set; T.storage.set = (k, v) => { if (String(k).startsWith('layout-')) throw new Error('full'); return set(k, v) }
  await mount(T)
  await key(sep('Resize folders'), { key: 'ArrowLeft' })
  assert.equal(rootEl().style.getPropertyValue('--hn-side-w'), '194px', 'unsaveable pref still applies for this visit')
  assert.deepEqual(W.writes, []); assert.deepEqual(T.writes, [])
})

test('pointer drag previews widths without remounting the editor and commits once on release', async () => {
  const W = createWorld(); await mount(W)
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor'); assert.ok(editor)
  editor.innerHTML += '<div>Unsaved DOM witness</div>'
  const snapshot = editor.innerHTML
  const s = sep('Resize note list')
  await pointer(s, 'pointerdown', 500)
  assert.ok(s.classList.contains('is-dragging'))
  await pointer(s, 'pointermove', 540)
  await pointer(s, 'pointermove', 580)
  assert.equal(rootEl().style.getPropertyValue('--hn-list-w'), '370px', 'start 290 + 80')
  assert.equal(s.getAttribute('aria-valuenow'), '370')
  assert.equal(prefWrites(W, 'layout-list-width').length, 0, 'no pref write per move')
  await pointer(s, 'pointerup', 580); await tick()
  assert.ok(!s.classList.contains('is-dragging'))
  assert.deepEqual(prefWrites(W, 'layout-list-width').map(([, v]) => v), [370])
  await pointer(s, 'pointermove', 900); await tick()
  assert.equal(rootEl().style.getPropertyValue('--hn-list-w'), '370px', 'moves after release are ignored')
  await pointer(s, 'pointerdown', 100); await pointer(s, 'pointerup', 100); await tick()
  assert.equal(prefWrites(W, 'layout-list-width').length, 1, 'a click without movement writes nothing')
  await pointer(sep('Resize folders'), 'pointerdown', 210); await pointer(sep('Resize folders'), 'pointermove', 0); await pointer(sep('Resize folders'), 'pointerup', 0); await tick()
  assert.equal(W.store.get('layout-sidebar-width'), 140, 'drag clamps to min')
  assert.strictEqual(q('.hn-editor'), editor); assert.equal(editor.innerHTML, snapshot)
  assert.ok(row('Alpha revised today').classList.contains('is-active'))
  assert.deepEqual(W.writes, [])
})

test('collapse folders by button, separator Enter, Cmd+\\ and Ctrl+\\; remembered; selection and editor kept', async () => {
  const W = createWorld(); const h = await mount(W)
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor')
  await click(btn('Hide folders'))
  assert.ok(cls('is-folders-collapsed'))
  assert.equal(btn('Show folders').getAttribute('aria-expanded'), 'false')
  assert.equal(W.store.get('layout-folders-collapsed'), true)
  assert.equal(sep('Resize folders').getAttribute('aria-valuenow'), '0')
  assert.equal(cols().length, 2, 'sidebar stays mounted (CSS hides it), keeping folder tree state')
  await key(sep('Resize folders'), { key: 'Enter' })
  assert.ok(!cls('is-folders-collapsed'))
  await key(editor, CMD_BACKSLASH)
  assert.ok(cls('is-folders-collapsed'), 'Cmd+\\ from inside the editor')
  await key(rootEl(), { key: '\\', ctrlKey: true })
  assert.ok(!cls('is-folders-collapsed'), 'Ctrl+\\ (Windows)')
  // Keyboard focus in the sidebar is not stranded when it collapses.
  const folder = qa('.hn-folder').find((f) => f.textContent.includes('Project'))
  folder.focus(); assert.equal(document.activeElement, folder)
  const ev = await key(folder, CMD_BACKSLASH)
  assert.equal(ev.defaultPrevented, true)
  assert.ok(cls('is-folders-collapsed'))
  assert.equal(document.activeElement, btn('Show folders'))
  // Collapsed: ArrowRight on the separator restores before resizing; drag from the edge restores too.
  await key(sep('Resize folders'), { key: 'ArrowRight' }); assert.ok(!cls('is-folders-collapsed'))
  await click(btn('Hide folders'))
  await pointer(sep('Resize folders'), 'pointerdown', 0); await pointer(sep('Resize folders'), 'pointermove', 250); await pointer(sep('Resize folders'), 'pointerup', 250); await tick()
  assert.ok(!cls('is-folders-collapsed')); assert.equal(W.store.get('layout-sidebar-width'), 250, 'dragging out from the edge follows the pointer')
  await click(btn('Hide folders'))
  await h.unmount(); await mount(W)
  assert.ok(cls('is-folders-collapsed'), 'collapsed state remembered')
  assert.ok(row('Alpha revised today').classList.contains('is-active'), 'remembered note still selected')
  assert.strictEqual(editor.isConnected, false)
  assert.deepEqual(W.writes, [])
})

test('focus mode: Shift+Cmd+\\ needs an open note, hides both panes, keeps the editor DOM; Esc exits; guarded Esc', async () => {
  const W = createWorld(); await mount(W)
  await key(rootEl(), CMD_SHIFT_BACKSLASH)
  assert.ok(!cls('is-focus'), 'nothing to focus without a selection')
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor')
  editor.innerHTML += '<div>Unsaved DOM witness</div>'
  const snapshot = editor.innerHTML
  editor.focus()
  await key(editor, CMD_SHIFT_BACKSLASH)
  assert.ok(cls('is-focus'))
  assert.match(css(), /\.hn-root\.is-focus>\.hn-col,\.hn-root\.is-focus>\.hn-divider\{display:none\}/)
  assert.match(css(), /\.hn-root\.is-focus\{grid-template-columns:minmax\(0,1fr\)\}/)
  const exit = q('.hn-focus-exit'); assert.ok(exit); assert.equal(exit.textContent, 'Exit Focus')
  assert.equal(document.activeElement, editor, 'typing focus stays in the editor')
  assert.strictEqual(q('.hn-editor'), editor); assert.equal(editor.innerHTML, snapshot)
  // Esc owned by a field, a dialog, or already handled does not leave focus mode.
  const field = document.createElement('input'); q('.hn-detail').append(field)
  await key(field, { key: 'Escape' }); assert.ok(cls('is-focus'), 'Esc from a field')
  field.remove()
  const dialog = document.createElement('div'); dialog.setAttribute('role', 'dialog'); q('.hn-detail').append(dialog)
  await key(editor, { key: 'Escape' }); assert.ok(cls('is-focus'), 'Esc while a dialog is open')
  dialog.remove()
  const stop = (e) => e.preventDefault(); editor.addEventListener('keydown', stop)
  await key(editor, { key: 'Escape' }); assert.ok(cls('is-focus'), 'Esc a child already handled')
  editor.removeEventListener('keydown', stop)
  const ev = await key(editor, { key: 'Escape' })
  assert.ok(!cls('is-focus')); assert.equal(ev.defaultPrevented, true)
  assert.equal(document.activeElement, editor)
  assert.strictEqual(q('.hn-editor'), editor); assert.equal(editor.innerHTML, snapshot)
  // Toggle on/off with the shortcut and leave via Exit Focus; focus returns where it was.
  await key(editor, { key: '|', code: 'Backslash', ctrlKey: true, shiftKey: true }); assert.ok(cls('is-focus'), 'Ctrl+Shift+\\')
  await key(editor, CMD_SHIFT_BACKSLASH); assert.ok(!cls('is-focus'))
  const enter = btn('Focus on note'); assert.ok(enter); enter.focus()
  await click(enter)
  assert.ok(cls('is-focus'))
  assert.equal(document.activeElement, q('.hn-focus-exit'), 'focus moves off the hidden control to Exit Focus')
  await click(q('.hn-focus-exit'))
  assert.ok(!cls('is-focus')); assert.equal(q('.hn-focus-exit'), null)
  assert.equal(document.activeElement, btn('Focus on note'), 'focus returns to the control that entered')
  // Cmd+\ while focused leaves focus mode and shows folders.
  await click(btn('Hide folders')); await key(editor, CMD_SHIFT_BACKSLASH)
  await key(editor, CMD_BACKSLASH)
  assert.ok(!cls('is-focus')); assert.ok(!cls('is-folders-collapsed'))
  assert.equal(W.store.get('layout-folders-collapsed'), false)
  assert.equal(prefWrites(W, 'focus').length, 0)
  assert.ok(!W.prefWrites.some(([k]) => /focus/i.test(k)), 'focus mode is per visit, not stored')
  assert.deepEqual(W.writes, [])
})

test('double-click delegation: note and report rows enter focus; folder rename and attachment save keep their double-click', async () => {
  const W = createWorld(); const base = W.rest
  W.rest = async (path, options = {}) => path === '/attachments' ? { attachments: [{ id: 'att1', note_id: 'a', filename: 'synthetic.txt', kind: 'file', size: 4, created_at: NOW / 1000 }] } : base(path, options)
  await mount(W)
  const r = row('Alpha revised today')
  await React.act(async () => { r.dispatchEvent(new window.MouseEvent('dblclick', { bubbles: true, cancelable: true, detail: 2, shiftKey: true })) }); await tick()
  assert.ok(!cls('is-focus'), 'modified double-click (multi-select gestures) is left alone')
  await dblclick(r)
  assert.ok(cls('is-focus')); assert.ok(r.classList.contains('is-active'))
  assert.equal(document.activeElement, q('.hn-focus-exit'))
  await key(q('.hn-focus-exit'), { key: 'Escape' })
  assert.ok(!cls('is-focus'))
  assert.equal(document.activeElement, row('Alpha revised today'), 'focus returns to the row')
  await dblclick(row('Kept synthetic report'))
  assert.ok(q('.hn-report')); assert.ok(cls('is-focus'), 'reports focus too')
  await click(q('.hn-focus-exit'))
  // Folder rows: double-click renames, never focus.
  const folder = qa('.hn-folder').find((f) => f.textContent.includes('Project'))
  await dblclick(folder)
  assert.ok(!cls('is-focus')); assert.ok(q('.hn-folder input'), 'rename still opens')
  await key(q('.hn-folder input'), { key: 'Escape' })
  // Attachment browser rows: double-click keeps "save a copy".
  await click(qa('.hn-folder').find((f) => f.textContent.includes('Attachments'))); await tick(50)
  const file = row('synthetic.txt'); assert.ok(file)
  await dblclick(file)
  assert.ok(!cls('is-focus'))
  assert.ok(W.calls.some((c) => c.path.startsWith('/attachments/att1')), 'attachment double-click handler still ran')
  assert.deepEqual(W.writes, [])
})

test('Shift+Cmd/Ctrl+F focuses the list search from anywhere, leaving focus mode first', async () => {
  const W = createWorld(); await mount(W)
  const search = q('.hn-search'); assert.equal(search.getAttribute('placeholder'), 'Search')
  await click(row('Alpha revised today'))
  const editor = q('.hn-editor'); editor.focus()
  const ev = await key(editor, { key: 'F', metaKey: true, shiftKey: true })
  assert.equal(ev.defaultPrevented, true)
  assert.equal(document.activeElement, search)
  await key(editor, CMD_SHIFT_BACKSLASH); assert.ok(cls('is-focus'))
  await key(editor, { key: 'f', ctrlKey: true, shiftKey: true })
  assert.ok(!cls('is-focus'))
  assert.equal(document.activeElement, q('.hn-search'))
  assert.strictEqual(q('.hn-editor'), editor, 'editor not remounted')
  const plain = await key(editor, { key: 'f', metaKey: true })
  assert.equal(plain.defaultPrevented, true)
  assert.equal(document.activeElement, q('.hn-find input'))
  assert.deepEqual(W.writes, [])
})

test('narrow widths keep the one-pane Back path: layout toggles are no-ops and search returns to the list', async () => {
  const W = createWorld(); await mount(W)
  Object.defineProperty(rootEl(), 'clientWidth', { configurable: true, get: () => 375 })
  await click(row('Alpha revised today'))
  assert.ok(cls('has-detail'))
  const back = qa('.hn-detail button').find((b) => b.textContent.includes('Back')); assert.ok(back)
  await key(q('.hn-editor'), CMD_SHIFT_BACKSLASH); assert.ok(!cls('is-focus'))
  await key(q('.hn-editor'), CMD_BACKSLASH); assert.ok(!cls('is-folders-collapsed'))
  await dblclick(row('Beta created today')); assert.ok(!cls('is-focus'))
  await pointer(sep('Resize note list'), 'pointerdown', 300); await pointer(sep('Resize note list'), 'pointermove', 400); await pointer(sep('Resize note list'), 'pointerup', 400); await tick()
  assert.equal(rootEl().style.getPropertyValue('--hn-list-w'), '', 'no hidden resize at narrow widths')
  await key(q('.hn-editor'), { key: 'f', metaKey: true, shiftKey: true }); await tick(30)
  assert.ok(!cls('has-detail'), 'search uses the existing Back path')
  assert.equal(document.activeElement, q('.hn-search'))
  // Focus mode started wide ends when the detail closes (Back), never trapping the list away.
  Object.defineProperty(rootEl(), 'clientWidth', { configurable: true, get: () => 1440 })
  await click(row('Alpha revised today'))
  await key(q('.hn-editor'), CMD_SHIFT_BACKSLASH); assert.ok(cls('is-focus'))
  await click(qa('.hn-detail button').find((b) => b.textContent.includes('Back')))
  assert.ok(!cls('has-detail')); assert.ok(!cls('is-focus'))
  assert.deepEqual(W.writes, [])
})
