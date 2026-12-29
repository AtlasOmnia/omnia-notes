// Run: node --experimental-vm-modules --test plugin.test.mjs
// Loads plugin.js in a vm with a stubbed SDK: checks syntax, import surface,
// registrations, and the pure helpers (sanitizer, grouping, summaries).
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

const src = readFileSync(new URL('./plugin.js', import.meta.url), 'utf8')

test('imports only the allowed module specifiers', () => {
  const specs = [...src.matchAll(/^import[\s\S]*?from\s+'([^']+)'/gm)].map((m) => m[1])
  assert.deepEqual([...new Set(specs)].sort(), ['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])
})

test('every SDK identifier used is imported', () => {
  const imported = src.match(/import \{([^}]+)\} from '@hermes\/plugin-sdk'/)[1].split(',').map((s) => s.trim()).filter(Boolean)
  for (const name of ['Button', 'Codicon', 'ErrorState', 'GlyphSpinner', 'PALETTE_AREA', 'ROUTES_AREA', 'SIDEBAR_NAV_AREA', 'host', 'useQuery', 'useQueryClient']) {
    assert.ok(imported.includes(name), `${name} imported`)
  }
  for (const name of imported) assert.ok(src.split(name).length > 2, `${name} used`)
})

async function load(overrides = {}) {
  const sdk = {
    Button: 'Button', Codicon: 'Codicon', ErrorState: 'ErrorState', GlyphSpinner: 'GlyphSpinner',
    PALETTE_AREA: 'palette', ROUTES_AREA: 'routes', SIDEBAR_NAV_AREA: 'nav',
    host: { navigate: () => {}, notify: () => {} }, useQuery: () => ({}), useQueryClient: () => ({})
  }
  const react = { useCallback: (f) => f, useEffect: () => {}, useLayoutEffect: () => {}, useMemo: (f) => f(), useRef: (v) => ({ current: v }), useState: (v) => [typeof v === 'function' ? v() : v, () => {}] }
  const jsxrt = { jsx: (t, p) => ({ t, p }), jsxs: (t, p) => ({ t, p }) }
  Object.assign(sdk, overrides.sdk)
  Object.assign(react, overrides.react)
  const ctxGlobals = vm.createContext({ ...overrides.globals, console, Date, Set, Map, Object, Array, String, Math, JSON, Promise, setTimeout, clearTimeout, TextEncoder, TextDecoder, btoa, atob, Uint8Array, crypto: globalThis.crypto, Error, Number })
  const mod = new vm.SourceTextModule(src + '\nexport { Sidebar, FolderRow, SmartFolderDialog, NoteList };', { context: ctxGlobals })
  await mod.link(async (spec) => {
    const exportsFor = spec === '@hermes/plugin-sdk' ? sdk : spec === 'react' ? react : jsxrt
    const names = Object.keys(exportsFor)
    const m = new vm.SyntheticModule(names, function () { for (const n of names) this.setExport(n, exportsFor[n]) }, { context: ctxGlobals })
    return m
  })
  await mod.evaluate()
  return mod.namespace
}

const canVm = typeof vm.SourceTextModule === 'function'

test('registers route, nav and palette commands', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  const regs = []
  ns.default.register({ register: (c) => regs.push(c), rest: async () => ({}), storage: { get: (k, f) => f, set() {} } })
  assert.equal(ns.default.id, 'hermes-notes')
  const byId = Object.fromEntries(regs.map((r) => [r.id, r]))
  assert.equal(byId.route.area, 'routes')
  assert.equal(byId.route.data.path, '/notes')
  assert.equal(byId.nav.data.codicon, 'note')
  assert.equal(typeof byId.open.data.run, 'function')
  assert.equal(typeof byId.new.data.run, 'function')
})

test('pure helpers', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  assert.equal(JSON.stringify(ns.htmlToLines('<h1>Title</h1><div>a &amp; b</div><ul><li>one</li></ul>')), JSON.stringify(['Title', 'a & b', 'one']))
  const s = ns.summarizeNote({ id: 'x', html: '<div>Hello</div><div>world</div>', updated_at: 1 })
  assert.equal(s.title, 'Hello'); assert.equal(s.snippet, 'world'); assert.equal(s.folder_id, 'notes')
  const now = new Date(2026, 9, 18, 12).getTime()
  const t = (d) => (now - d * 86400000) / 1000
  assert.equal(ns.sectionFor(t(0), now), 'Today')
  assert.equal(ns.sectionFor(t(1), now), 'Yesterday')
  assert.equal(ns.sectionFor(t(4), now), 'Previous 7 Days')
  assert.equal(ns.sectionFor(t(20), now), 'Previous 30 Days')
  const groups = ns.groupNotes([
    { id: 'a', updated_at: t(0) }, { id: 'b', updated_at: t(1), pinned: true }, { id: 'c', updated_at: t(1) },
    { id: 'd', updated_at: t(0), pinned: true, deleted_at: 5 }
  ], now)
  assert.equal(JSON.stringify(groups.map((g) => [g.name, g.notes.map((n) => n.id)])), JSON.stringify([['Pinned', ['b']], ['Today', ['a', 'd']], ['Yesterday', ['c']]]))
})

test('remote revisions replace an idle editor only', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const { isNewerRemote } = await load()
  assert.equal(isNewerRemote(4, 0, false, false), true)   // edited on another device, idle here
  assert.equal(isNewerRemote(4, 4, false, false), false)  // same revision
  assert.equal(isNewerRemote(3, 4, false, false), false)  // older fetch
  assert.equal(isNewerRemote(5, 4, true, false), false)   // unsaved local edits win (409 path handles it)
  assert.equal(isNewerRemote(5, 4, false, true), false)   // never swap under the cursor
})

test('attachment markup is escaped and typed', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const { attachmentHtml, formatBytes, summarizeNote, TABLE_HTML } = await load()
  const img = attachmentHtml({ id: 'abc123', kind: 'image', filename: '"><script>x</script>.png', size: 10 })
  assert.match(img, /^<div><img data-hn-att="abc123" alt="&quot;&gt;&lt;script&gt;/)
  assert.ok(!img.includes('<script>'))
  const file = attachmentHtml({ id: 'f1', kind: 'file', filename: 'Lease.pdf', size: 2_500_000 })
  assert.match(file, /class="hn-file" contenteditable="false" data-hn-att="f1"/)
  assert.match(file, /Lease\.pdf · 2\.4 MB/)
  assert.equal(formatBytes(512), '512 B')
  assert.equal(formatBytes(2048), '2.0 KB')
  const s = summarizeNote({ id: 'n', html: `<div>Trip</div>${img}${file}${img}`, rev: 1 })
  assert.equal(s.attachments, 2)
  assert.equal(s.thumb, 'abc123')
  assert.match(TABLE_HTML, /^<table class="hn-table">/)
})

test('tags, smart folders, durations, link cards', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  assert.equal(JSON.stringify(ns.extractTags(['Trip #Travel #family', 'url example.com/#anchor C# and #travel again', '#2024 #ok'])), JSON.stringify(['travel', 'family', 'ok']))
  const now = Date.UTC(2026, 9, 18) 
  const n = { id: 'a', folder_id: 'notes', tags: ['work', 'ideas'], checklist: true, attachments: 0, pinned: false, updated_at: now / 1000 - 86400 * 3 }
  assert.ok(ns.matchesSmart(n, { tags: ['work', 'home'], match: 'any' }, now))
  assert.ok(!ns.matchesSmart(n, { tags: ['work', 'home'], match: 'all' }, now))
  assert.ok(ns.matchesSmart(n, { checklists: true, days: 7 }, now))
  assert.ok(!ns.matchesSmart(n, { days: 1 }, now))
  assert.ok(!ns.matchesSmart(n, { attachments: true }, now))
  assert.ok(!ns.matchesSmart(n, { folders: ['other'] }, now))
  assert.ok(!ns.matchesSmart({ ...n, deleted_at: 1 }, { tags: ['work'] }, now))
  assert.equal(ns.formatDuration(75.4), '1:15')
  assert.equal(ns.linkCardHtml({ url: 'javascript:alert(1)', title: 'x' }), '')
  const card = ns.linkCardHtml({ url: 'https://ex.com/?a=1&b="2"', title: '<b>Hi</b>', description: 'd', site: 'ex.com' })
  assert.match(card, /^<a class="hn-link" contenteditable="false" href="https:\/\/ex\.com\/\?a=1&amp;b=&quot;2&quot;">/)
  assert.ok(card.includes('&lt;b&gt;Hi&lt;/b&gt;') && !card.includes('<b>'))
  const audio = ns.attachmentHtml({ id: 'att_1', filename: 'Rec <1>.webm', kind: 'audio', size: 2048, duration: 61 })
  assert.ok(audio.includes('class="hn-audio"') && audio.includes('Rec &lt;1&gt;.webm · 1:01'))
  assert.equal(ns.safeFilename('a/b:c*?"<>|'), 'a-b-c-')
  const s = ns.summarizeNote({ id: 'x', html: '<div>Hi #Tag</div><ul class="hn-checklist"><li data-checked="false">y</li></ul>', locked: false })
  assert.equal(JSON.stringify([s.tags, s.checklist, s.locked]), JSON.stringify([['tag'], true, false]))
  const l = ns.summarizeNote({ id: 'x', html: '', locked: true, locked_title: 'Bank', enc: {} })
  assert.equal(JSON.stringify([l.title, l.snippet, l.tags, l.locked]), JSON.stringify(['Bank', 'Locked', [], true]))
})

test('locked-note crypto round-trips and rejects a wrong password', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  const bytes = new Uint8Array([0, 1, 2, 250, 255])
  assert.deepEqual([...ns.fromB64(ns.toB64(bytes))], [...bytes])
  const lock = await ns.createLock('correct horse', 200_000)
  assert.equal(typeof lock.salt, 'string')
  assert.ok(!JSON.stringify({ salt: lock.salt, iter: lock.iter, check: lock.check }).includes('correct horse'))
  const enc = await ns.encryptText(lock.key, '<div>secret 1234</div>')
  assert.ok(!enc.ct.includes('secret'))
  const key = await ns.unlockWith({ salt: lock.salt, iter: lock.iter, check: lock.check }, 'correct horse')
  assert.equal(await ns.decryptText(key, enc), '<div>secret 1234</div>')
  await assert.rejects(ns.unlockWith({ salt: lock.salt, iter: lock.iter, check: lock.check }, 'wrong'), /Wrong password/)
  const enc2 = await ns.encryptText(lock.key, '<div>secret 1234</div>')
  assert.notEqual(enc.iv, enc2.iv)
})

test('note cards and folders claim right-click from the Hermes pane menu', async () => {
  const fs = await import('node:fs')
  const src = fs.readFileSync(new URL('./plugin.js', import.meta.url), 'utf8')
  assert.match(src, /OWN_MENU = \{ 'data-hermes-context-menu-trigger': 'hermes-notes' \}/)
  const row = src.slice(src.indexOf("className: `hn-row${n.id === noteId"), src.indexOf("className: `hn-row${n.id === noteId") + 700)
  assert.ok(row.includes('...OWN_MENU') && row.includes('onContextMenu: (e) => openMenu(e, noteMenu(n))'))
  const folder = src.slice(src.indexOf('function FolderRow('), src.indexOf('function FolderRow(') + 1500)
  assert.ok(folder.includes('...OWN_MENU') && folder.includes('openMenu(e'))
  assert.ok(src.includes('jsx(ContextMenuHost, {})'))
  assert.ok(!/['"`]New session/.test(src), 'Notes must never render a New session item')
})

test('new-session draft wraps the note and caps size', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  const d = ns.sessionDraft(' Trip plan ', '- [ ] passports\n')
  assert.equal(d, 'Here is my note “Trip plan”:\n\n---\n- [ ] passports\n---\n\n')
  const big = ns.sessionDraft('Big', 'x'.repeat(50_000))
  assert.ok(big.includes('[…note truncated for the chat]') && big.length < 40_200)
  assert.ok(ns.sessionDraft('', '').includes('“Untitled”'))
})

const nestedFolders = [
  { id: 'notes', name: 'Notes', builtin: true },
  { id: 'school', name: 'School' },
  { id: 'work', name: 'Work', parent_id: null },
  { id: 'math', name: 'Math', parent_id: 'school' },
  { id: 'algebra', name: 'Algebra', parent_id: 'math' },
  { id: 'art', name: 'Art', parent_id: 'school' }
]
const plain = (v) => JSON.parse(JSON.stringify(v))
const elements = (el) => !el || typeof el !== 'object' ? [] : [el, ...(Array.isArray(el.p?.children) ? el.p.children : [el.p?.children]).flatMap(elements)]

test('folder helpers preserve sibling order, full paths and immutable source', { skip: !canVm }, async () => {
  const ns = await load()
  const before = JSON.stringify(nestedFolders)
  const tree = ns.buildFolderTree(nestedFolders)
  assert.deepEqual(plain(tree.map((f) => f.id)), ['notes', 'school', 'work'])
  assert.deepEqual(plain(tree[1].children.map((f) => f.id)), ['math', 'art'])
  assert.equal(ns.folderPath(nestedFolders, 'algebra'), 'School / Math / Algebra')
  assert.equal(ns.folderPath(nestedFolders, 'missing'), '')
  assert.deepEqual(plain(ns.descendantIds(nestedFolders, 'school')), ['math', 'algebra', 'art'])
  assert.deepEqual(plain(ns.descendantIds(nestedFolders, 'missing')), [])
  assert.equal(JSON.stringify(nestedFolders), before)
})

test('folder helpers recover unknown parents, builtin parents, self-links and cycles', { skip: !canVm }, async () => {
  const ns = await load()
  const folders = [...nestedFolders, { id: 'orphan', name: 'Orphan', parent_id: 'missing' },
    { id: 'bad', name: 'Bad', parent_id: 'notes' }, { id: 'self', name: 'Self', parent_id: 'self' },
    { id: 'a', name: 'A', parent_id: 'b' }, { id: 'b', name: 'B', parent_id: 'a' },
    { id: 'c', name: 'C', parent_id: 'a' }]
  const flatten = (nodes) => nodes.flatMap((n) => [n.id, ...flatten(n.children)])
  const ids = flatten(ns.buildFolderTree(folders))
  assert.equal(ids.length, folders.length)
  assert.equal(new Set(ids).size, folders.length)
  for (const id of ['orphan', 'bad', 'self', 'a', 'b']) assert.equal(ns.buildFolderTree(folders).find((f) => f.id === id).parent_id, null)
  assert.equal(ns.folderPath(folders, 'c'), 'A / C')
  assert.deepEqual(plain(ns.buildFolderTree([])), [])
})

test('folder move targets exclude builtin, self, descendants and current parent', { skip: !canVm }, async () => {
  const ns = await load()
  const targets = (id) => plain(ns.validMoveTargets(nestedFolders, id).map((f) => f.id))
  assert.deepEqual(targets('school'), ['work'])
  assert.deepEqual(targets('math'), [null, 'art', 'work'])
  assert.deepEqual(targets('notes'), [])
  assert.deepEqual(targets('missing'), [])
})

// Small hook runner exercises event payloads and rerenders, without a host window.
async function sidebarHarness({ stored, storageError = false, missingStorage = false, reject = false, reports = null, noConfirm = false } = {}) {
  const slots = [], effects = [], calls = [], selections = [], messages = [], confirmations = [], writes = []
  let cursor = 0
  const storage = { getItem: () => { if (storageError) throw Error('denied'); return stored ?? null }, setItem: (key, value) => { if (storageError) throw Error('denied'); writes.push([key, value]) } }
  const ns = await load({
    react: {
      useState: (init) => { const i = cursor++; if (!(i in slots)) slots[i] = typeof init === 'function' ? init() : init; return [slots[i], (v) => { slots[i] = typeof v === 'function' ? v(slots[i]) : v }] },
      useEffect: (fn) => effects.push(fn),
      useLayoutEffect: (fn) => effects.push(fn)
    },
    sdk: { useQueryClient: () => ({ invalidateQueries: (v) => calls.push(['invalidate', v]), setQueryData: () => {} }), host: { notify: (v) => messages.push(v) } },
    globals: { ...(missingStorage ? {} : { localStorage: storage }), window: noConfirm ? {} : { confirm: (msg) => { confirmations.push(msg); return true } } }
  })
  ns.default.register({ register() {}, rest: async (path, opts) => { calls.push([path, plain(opts)]); if (reject) throw Error('Maximum folder depth is 5'); return { id: 'created' } }, storage: { get: (k, f) => f, set() {} } })
  const state = { folders: nestedFolders, notes: [{ id: '1', folder_id: 'school' }, { id: '2', folder_id: 'math' }, { id: '3', folder_id: 'algebra' }, { id: '4', folder_id: 'math', deleted_at: 1 }] }
  const render = (folderId = 'math') => { cursor = 0; effects.length = 0; const tree = ns.Sidebar({ state, folderId, onSelect: (id) => selections.push(id), reports }); effects.forEach((fn) => fn()); return elements(tree).filter((el) => el.t === ns.FolderRow) }
  return { ns, render, state, calls, selections, messages, confirmations, writes }
}

test('sidebar renders tree order and own counts; persists disclosure without selection', { skip: !canVm }, async () => {
  const h = await sidebarHarness({ stored: '["school"]' })
  let rows = h.render()
  assert.ok(!rows.some((r) => r.p.name === 'Math'))
  rows.find((r) => r.p.name === 'School').p.onToggle()
  rows = h.render()
  assert.deepEqual(rows.filter((r) => r.p.depth != null).map((r) => [r.p.name, r.p.depth, r.p.count]), [['Notes', 0, 0], ['School', 0, 1], ['Math', 1, 1], ['Algebra', 2, 1], ['Art', 1, 0], ['Work', 0, 0]])
  assert.deepEqual(h.selections, [])
  assert.equal(h.writes.at(-1)[0], 'hermes-notes:collapsed')
  assert.deepEqual(JSON.parse(h.writes.at(-1)[1]), [])
  for (const options of [{ storageError: true }, { stored: '{}' }, { stored: 'oops' }, { missingStorage: true }]) assert.ok((await sidebarHarness(options)).render().some((r) => r.p.name === 'Math'))
})

test('New Subfolder expands parent, creates inline with parent_id and selects result', { skip: !canVm }, async () => {
  const h = await sidebarHarness({ stored: '["school"]' })
  h.render().find((r) => r.p.name === 'School').p.menuItems.find((m) => m.label === 'New Subfolder').onSelect()
  const rows = h.render()
  const index = rows.findIndex((r) => r.p.name === 'School')
  assert.equal(rows[index + 1].p.name, 'New Folder')
  assert.equal(rows[index + 1].p.depth, 1)
  await rows[index + 1].p.onEditDone('  Physics  ')
  assert.deepEqual(h.calls[0], ['/folders', { method: 'POST', body: { name: 'Physics', parent_id: 'school' } }])
  assert.deepEqual(h.selections, ['created'])
})

test('folder menu moves to full-path target or top level and reports backend errors', { skip: !canVm }, async () => {
  const h = await sidebarHarness()
  const menu = h.render().find((r) => r.p.name === 'Algebra').p.menuItems
  assert.ok(menu.some((m) => m.label === 'School / Art'))
  await menu.find((m) => m.label === 'Top Level').onSelect()
  assert.deepEqual(h.calls[0], ['/folders/algebra', { method: 'PUT', body: { parent_id: null } }])
  const bad = await sidebarHarness({ reject: true })
  await bad.render().find((r) => r.p.name === 'Math').p.menuItems.find((m) => m.label === 'Work').onSelect()
  assert.match(bad.messages[0].message, /Maximum folder depth is 5/)
  assert.equal(bad.messages[0].kind, 'error')
})

test('delete counts descendants and live notes, redirects deleted descendant selection', { skip: !canVm }, async () => {
  const h = await sidebarHarness()
  await h.render('algebra').find((r) => r.p.name === 'School').p.onDelete()
  assert.equal(h.confirmations[0], 'Delete folder “School” and its 3 subfolders? Its 3 notes will move to Recently Deleted.')
  assert.deepEqual(h.calls[0], ['/folders/school', { method: 'DELETE' }])
  assert.deepEqual(h.selections, ['__all__'])
  const untouched = await sidebarHarness()
  await untouched.render('work').find((r) => r.p.name === 'School').p.onDelete()
  assert.deepEqual(untouched.selections, [])
})

test('disclosure stops row selection and inline edit commits only once', { skip: !canVm }, async () => {
  const ns = await load()
  let toggles = 0, stopped = 0
  const row = ns.FolderRow({ name: 'School', depth: 1, hasChildren: true, collapsed: true, onToggle: () => toggles++ })
  assert.equal(row.p.style.paddingLeft, 22)
  const button = row.p.children[0]
  button.p.onClick({ stopPropagation: () => stopped++ })
  assert.equal(toggles, 1); assert.equal(stopped, 1)
  assert.equal(button.p.children.p.name, 'chevron-right')
  for (const key of ['Enter', 'Escape']) {
    const values = []
    const edit = ns.FolderRow({ name: 'Draft', editing: true, onEditDone: (v) => values.push(v) })
    const input = edit.p.children.find((el) => el?.t === 'input')
    input.p.onKeyDown({ key, stopPropagation() {}, preventDefault() {} })
    input.p.onBlur()
    assert.deepEqual(values, [key === 'Escape' ? null : 'Draft'])
  }
})

test('all folder pickers use full paths and folder note filter stays direct-only', { skip: !canVm }, async () => {
  const ns = await load()
  const dialog = elements(ns.SmartFolderDialog({ initial: {}, folders: nestedFolders, tags: [], onClose() {} }))
  assert.equal(dialog.find((el) => el.t === 'option' && el.p.value === 'math').p.children, 'School / Math')
  assert.match(src, /label: folderPath\(state\.folders, f\.id\)/)
  assert.equal((src.match(/children: folderPath\(folders, f\.id\)/g) || []).length, 2)
  assert.match(src, /n\.folder_id === folderId/)
})

test('treeOrder lists parents before their children', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const mod = await load()
  const folders = [
    { id: 'notes', name: 'Notes', builtin: true, parent_id: null },
    { id: 'c', name: 'Child', parent_id: 'p' },
    { id: 'z', name: 'Zed', parent_id: null },
    { id: 'p', name: 'Parent', parent_id: null }
  ]
  assert.equal(JSON.stringify(mod.treeOrder(folders).map((f) => f.id)), JSON.stringify(['notes', 'z', 'p', 'c']))
})

test('dropAction allows only meaningful note and folder drops', { skip: !canVm }, async () => {
  const ns = await load()
  const notes = [{ id: 'n1', folder_id: 'math' }, { id: 'n2' }, { id: 'gone', folder_id: 'work', deleted_at: 5 }]
  const act = (drag, target) => JSON.stringify(ns.dropAction(drag, target, nestedFolders, notes))
  // notes
  assert.equal(act({ kind: 'note', id: 'n1' }, { type: 'folder', id: 'work' }), JSON.stringify({ kind: 'move-note', id: 'n1', folder_id: 'work' }))
  assert.equal(act({ kind: 'note', id: 'n1' }, { type: 'folder', id: 'notes' }), JSON.stringify({ kind: 'move-note', id: 'n1', folder_id: 'notes' }))
  assert.equal(act({ kind: 'note', id: 'n1' }, { type: 'folder', id: 'math' }), 'null') // already there
  assert.equal(act({ kind: 'note', id: 'n2' }, { type: 'folder', id: 'notes' }), 'null') // no folder_id = Notes
  assert.equal(act({ kind: 'note', id: 'n1' }, { type: 'trash' }), JSON.stringify({ kind: 'trash-note', id: 'n1' }))
  assert.equal(act({ kind: 'note', id: 'gone' }, { type: 'folder', id: 'math' }), 'null')
  assert.equal(act({ kind: 'note', id: 'gone' }, { type: 'trash' }), 'null')
  assert.equal(act({ kind: 'note', id: 'n1' }, { type: 'top' }), 'null')
  assert.equal(act({ kind: 'note', id: 'n1' }, { type: 'folder', id: 'ghost' }), 'null')
  assert.equal(act({ kind: 'note', id: 'missing' }, { type: 'trash' }), 'null')
  // folders
  assert.equal(act({ kind: 'folder', id: 'algebra' }, { type: 'folder', id: 'work' }), JSON.stringify({ kind: 'move-folder', id: 'algebra', parent_id: 'work' }))
  assert.equal(act({ kind: 'folder', id: 'algebra' }, { type: 'top' }), JSON.stringify({ kind: 'move-folder', id: 'algebra', parent_id: null }))
  assert.equal(act({ kind: 'folder', id: 'work' }, { type: 'top' }), 'null') // already top level
  assert.equal(act({ kind: 'folder', id: 'school' }, { type: 'folder', id: 'algebra' }), 'null') // into own descendant
  assert.equal(act({ kind: 'folder', id: 'school' }, { type: 'folder', id: 'school' }), 'null')
  assert.equal(act({ kind: 'folder', id: 'algebra' }, { type: 'folder', id: 'math' }), 'null') // current parent
  assert.equal(act({ kind: 'folder', id: 'math' }, { type: 'folder', id: 'notes' }), 'null') // builtin can't nest
  assert.equal(act({ kind: 'folder', id: 'notes' }, { type: 'folder', id: 'work' }), 'null') // builtin can't move
  assert.equal(act({ kind: 'folder', id: 'math' }, { type: 'trash' }), 'null') // no delete-by-drag for folders
  assert.equal(act(null, { type: 'trash' }), 'null')
})

const fakeEvent = (extra = {}) => {
  const ev = { prevented: false, stopped: false, dataTransfer: { types: [], data: {}, setData(t, v) { this.types.push(t); this.data[t] = v } }, preventDefault() { this.prevented = true }, stopPropagation() { this.stopped = true }, currentTarget: { contains: () => false }, ...extra }
  return ev
}

test('dragging a note onto a sidebar folder moves it; onto Recently Deleted trashes it', { skip: !canVm }, async () => {
  const h = await sidebarHarness()
  const rows = h.render()
  // start the drag from a note row's props (dragProps is shared with NoteList rows)
  h.ns.setActiveDrag({ kind: 'note', id: '1' })
  const work = rows.find((r) => r.p.name === 'Work')
  assert.ok(work.p.decideDrop(h.ns.getActiveDrag()))
  assert.equal(rows.find((r) => r.p.name === 'School').p.decideDrop(h.ns.getActiveDrag()), null) // note 1 already in School
  await work.p.onDropAction(work.p.decideDrop(h.ns.getActiveDrag()))
  assert.deepEqual(h.calls[0], ['/notes/1', { method: 'PUT', body: { folder_id: 'work' } }])
  const trash = rows.find((r) => r.p.name === 'Recently Deleted')
  await trash.p.onDropAction(trash.p.decideDrop({ kind: 'note', id: '2' }))
  assert.ok(h.calls.some((c) => c[0] === '/notes/2' && c[1].method === 'DELETE'))
  h.ns.setActiveDrag(null)
})

test('dragging a folder onto a folder nests it; onto the Folders heading un-nests it', { skip: !canVm }, async () => {
  const h = await sidebarHarness()
  const rows = h.render()
  const algebra = rows.find((r) => r.p.name === 'Algebra')
  assert.deepEqual(plain(algebra.p.drag), { kind: 'folder', id: 'algebra' })
  assert.equal(rows.find((r) => r.p.name === 'Notes').p.drag, undefined)
  const work = rows.find((r) => r.p.name === 'Work')
  await work.p.onDropAction(work.p.decideDrop({ kind: 'folder', id: 'algebra' }))
  assert.deepEqual(h.calls[0], ['/folders/algebra', { method: 'PUT', body: { parent_id: 'work' } }])
})

test('drop handlers accept valid drags, ignore invalid ones and expand collapsed folders on hover', { skip: !canVm }, async () => {
  const fs = await import('node:fs')
  const src = fs.readFileSync(new URL('./plugin.js', import.meta.url), 'utf8')
  assert.ok(src.includes("...(n.deleted_at ? {} : dragProps({ kind: 'note', id: n.id }))"), 'note rows are draggable unless deleted')
  assert.ok(src.includes("decideDrop: decide({ type: 'trash' })"), 'Recently Deleted accepts note drops')
  const h = await sidebarHarness({ stored: '["school"]' })
  let rows = h.render()
  const school = rows.find((r) => r.p.name === 'School')
  assert.equal(school.p.collapsed, true)
  // Render the FolderRow itself to get its DOM handlers.
  const timers = []
  const row = h.ns.FolderRow({ ...school.p })
  h.ns.setActiveDrag({ kind: 'folder', id: 'work' })
  const enter = fakeEvent()
  row.p.onDragEnter(enter)
  assert.ok(enter.prevented)
  const over = fakeEvent()
  row.p.onDragOver(over)
  assert.ok(over.prevented)
  assert.equal(over.dataTransfer.dropEffect, 'move')
  await new Promise((r) => setTimeout(r, h.ns.DRAG_EXPAND_MS + 60))
  rows = h.render()
  assert.ok(rows.some((r) => r.p.name === 'Math'), 'hovering a collapsed folder expands it')
  const drop = fakeEvent()
  row.p.onDrop(drop)
  assert.ok(drop.prevented && drop.stopped)
  assert.equal(h.ns.getActiveDrag(), null)
  // invalid drag: the handler leaves the event alone so the browser shows "no drop"
  h.ns.setActiveDrag({ kind: 'folder', id: 'school' })
  const bad = fakeEvent()
  row.p.onDragOver(bad)
  assert.equal(bad.prevented, false)
  h.ns.setActiveDrag(null)
  // drag start sets a custom type, never Files/text, so the editor's file drop ignores it
  const start = fakeEvent()
  h.ns.FolderRow({ ...rows.find((r) => r.p.name === 'Work').p }).p.onDragStart(start)
  assert.deepEqual(start.dataTransfer.types, [h.ns.FOLDER_DRAG_TYPE])
  assert.equal(start.dataTransfer.effectAllowed, 'move')
  assert.deepEqual(plain(h.ns.getActiveDrag()), { kind: 'folder', id: 'work' })
  h.ns.setActiveDrag(null)
})

test('version banner shows only when the server is newer than this UI copy', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  assert.equal(ns.compareVersions('0.2.10', '0.2.9'), 1)
  assert.equal(ns.compareVersions('0.3.0-beta.10','0.3.0-beta.2'), 1)
  assert.equal(ns.compareVersions('0.3.0-beta.1','0.3.0'), -1)
  assert.equal(ns.compareVersions('0.3.0-beta.1','0.2.3'), 1)
  assert.equal(ns.compareVersions('0.2.1', '0.2.1'), 0)
  assert.equal(ns.compareVersions('0.1.0', '0.2.0'), -1)
  assert.equal(ns.compareVersions('1.0', '1.0.0'), 0)
  assert.equal(ns.compareVersions('dev', '0.2.1'), null)
  assert.equal(ns.uiVersionMismatch('0.3.0'), true)
  assert.equal(ns.uiVersionMismatch(ns.UI_VERSION), false)
  assert.equal(ns.uiVersionMismatch('0.1.0'), false) // an older server is not this UI's problem
  assert.equal(ns.uiVersionMismatch(undefined), false)
  assert.equal(ns.uiVersionMismatch('garbage'), false)
})

test('UI_VERSION matches plugin.yaml', async () => {
  const fs = await import('node:fs')
  const src = fs.readFileSync(new URL('./plugin.js', import.meta.url), 'utf8')
  const yaml = fs.readFileSync(new URL('../plugin.yaml', import.meta.url), 'utf8')
  const ui = src.match(/export const UI_VERSION = '([^']+)'/)[1]
  const pkg = yaml.match(/^version:\s*["']?([0-9.]+(?:-beta\.\d+)?)/m)[1]
  assert.equal(ui, pkg)
  assert.ok(src.includes("healthQuery.data?.version ? jsx(VersionBanner"), 'NotesPage renders the banner from /health')
})

test('sync reliability helpers', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  const now = 100_000
  // A caret parked in the editor no longer blocks remote updates; recent typing does.
  assert.equal(ns.isActivelyTyping(now - 60_000, now, true, true), false)
  assert.equal(ns.isActivelyTyping(now - 500, now, true, true), true)
  assert.equal(ns.isActivelyTyping(now - 500, now, true, false), false)
  assert.equal(ns.isActivelyTyping(now - 500, now, false, true), false)
  assert.deepEqual([0, 1, 2, 3, 4, 5, 9].map(ns.retryDelay), [1000, 2000, 4000, 8000, 16000, 30000, 30000])
  const mem = new Map()
  const storage = { getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v), removeItem: (k) => mem.delete(k) }
  ns.writeBackup(storage, 'n1', '<div>draft</div>', 4)
  const b = ns.readBackup(storage, 'n1')
  assert.equal(b.html, '<div>draft</div>')
  assert.equal(ns.backupAction(b, 4), 'restore')
  assert.equal(ns.backupAction(b, 6), 'conflict-copy')
  assert.equal(ns.backupAction(null, 6), 'none')
  ns.clearBackup(storage, 'n1')
  assert.equal(ns.readBackup(storage, 'n1'), null)
  assert.ok(ns.conflictCopyHtml('<div>x</div>', 'Windows').startsWith('<div><b>Conflicted copy</b> — saved from Windows'))
  assert.equal(ns.syncLabel({ kind: 'retrying' }), 'Offline — will retry')
  assert.equal(ns.syncLabel({ kind: 'idle' }), '')
})

test('blank-note cleanup runs only on note switch/unmount (regression: new note vanished)', async () => {
  const fs = await import('node:fs')
  const src = fs.readFileSync(new URL('./plugin.js', import.meta.url), 'utf8')
  const i = src.indexOf('if_empty=true')
  const after = src.slice(i, i + 400)
  assert.match(after, /\}, \[noteId, queryClient\]\)/, 'cleanup effect must not depend on save/meta')
  const saveDeps = src.match(/\}, \[noteId, queryClient, preserveConflict[^\]]*\]\)/)[0]
  assert.ok(!/meta/.test(saveDeps), 'save must not change identity when the note loads')
})

test('device names and shortcut labels follow the computer', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  assert.deepEqual(['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'Mozilla/5.0 (X11; Linux x86_64)'].map((ua) => ns.deviceName(ua)), ['Mac', 'Windows', 'Linux'])
  assert.equal(ns.keyLabel('⇧⌘L', 'Mac'), '⇧⌘L')
  assert.deepEqual(['⌘B', '⇧⌘L', '⌥⇧⌘A', '⌥⌘−', '⇧⌘\\', '⇧↩', '↩'].map((k) => ns.keyLabel(k, 'Windows')), ['Ctrl+B', 'Ctrl+Shift+L', 'Ctrl+Alt+Shift+A', 'Ctrl+Alt+-', 'Ctrl+Shift+\\', 'Shift+Enter', 'Enter'])
  assert.equal(ns.keyLabel('⌘F', 'Linux'), 'Ctrl+F')
  assert.match(ns.micHelp('Windows'), /Privacy & security/)
  assert.match(ns.micHelp('Mac'), /System Settings/)
})
test('inline PDF helpers', { skip: !canVm && 'needs --experimental-vm-modules' }, async () => {
  const ns = await load()
  assert.equal(ns.isPdfName('Lease.PDF'), true)
  assert.equal(ns.isPdfName('lease.pdf.zip'), false)
  assert.equal(ns.isPdfName(null), false)
  assert.equal(ns.pdfRenderWidth(700, 2), 1600)
  assert.equal(ns.pdfRenderWidth(300, 1), 400)
  assert.equal(ns.pdfRenderWidth(5000, 2), 2000)
  assert.equal(ns.pdfRenderWidth(undefined), 800)
  assert.equal(ns.pdfViewHeight(300, null, 700), 300)                       // user's size wins
  assert.equal(ns.pdfViewHeight(99999, null, 700), 4000)
  assert.equal(ns.pdfViewHeight(0, { width: 612, height: 792 }, 400), Math.round(400 * 792 / 612) + 20)
  assert.equal(ns.pdfViewHeight(0, { width: 612, height: 792 }, 900), 560)   // capped at ~one screen
  assert.match(ns.pdfErrorText(new Error('503: {"detail":"PDF preview needs poppler on the computer running Hermes (winget install oschwartz10612.Poppler)"}')), /running Hermes \(winget install oschwartz10612\.Poppler\)\.$/)
  assert.match(ns.pdfErrorText(new Error('PDF preview needs poppler on the Mac (brew install poppler)')), /\(brew install poppler\)/) // older backend
  assert.match(ns.pdfErrorText(new Error("couldn't read this PDF (it may be password-protected or damaged)")), /password/)
  assert.equal(ns.pdfErrorText(new Error('boom')), 'Preview unavailable.')
})

// Real DOM (jsdom from NOTES_TEST_DEPS or ./harness/node_modules when present): the viewer is display-only.
let JSDOM = null
try {
  const { createRequire } = await import('node:module')
  JSDOM = createRequire(`${process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'}/`)('jsdom').JSDOM
} catch { JSDOM = null }

test('PDF viewer is added under PDF chips, reused, removed with its chip, and never saved', { skip: (!canVm && 'needs --experimental-vm-modules') || (!JSDOM && 'jsdom not installed') }, async () => {
  const dom = new JSDOM('<!doctype html><body><div id="ed"></div></body>')
  const w = dom.window
  const calls = []
  const ns = await load({ globals: { document: w.document, DOMParser: w.DOMParser, Blob: w.Blob, URL: { createObjectURL: () => 'blob:page' }, devicePixelRatio: 2 } })
  ns.default.register({
    register() {},
    storage: { get: (k, d) => d, set() {} },
    rest: async (path) => {
      calls.push(path)
      if (path.endsWith('/pdf')) return { pages: 3, total_pages: 3, width: 612, height: 792 }
      return { data: btoa('png') }
    }
  })
  const ed = w.document.getElementById('ed')
  const chip = (id, name) => `<div><span class="hn-file" contenteditable="false" data-hn-att="${id}" data-name="${name}">${name} · 1 MB</span>&nbsp;</div>`
  const stored = `<div>Trip</div>${chip('aa11', 'Lease.pdf')}<div>after</div>${chip('bb22', 'notes.txt')}`
  ed.innerHTML = stored
  ns.hydratePdfs(ed)
  const views = ed.querySelectorAll('[data-hn-ui="pdf"]')
  assert.equal(views.length, 1)
  assert.equal(views[0].getAttribute('data-for'), 'aa11')
  assert.equal(views[0].previousElementSibling.querySelector('.hn-file').getAttribute('data-hn-att'), 'aa11')
  assert.equal(views[0].getAttribute('contenteditable'), 'false')
  await new Promise((r) => setTimeout(r, 0))
  assert.equal(views[0].querySelectorAll('.hn-pdf-page').length, 3)
  assert.match(views[0].querySelector('.hn-pdf-meta').textContent, /^3 pages$/)
  assert.ok(calls.includes('/attachments/aa11/pdf'))
  // No IntersectionObserver in jsdom: the first pages load eagerly at a snapped width.
  assert.ok(calls.some((c) => /^\/attachments\/aa11\/pdf\/pages\/1\?w=(400|800|1200|1600|2000)$/.test(c)), calls.join(','))
  // The stored HTML is unchanged by the viewer.
  assert.equal(ns.sanitizeHtml(ed.innerHTML), ns.sanitizeHtml(stored))
  // Typing a new line between chip and viewer: the same viewer moves back under its chip.
  const v = views[0]
  const fresh = w.document.createElement('div'); fresh.textContent = 'new line'
  v.before(fresh)
  ns.hydratePdfs(ed)
  assert.equal(ed.querySelectorAll('[data-hn-ui="pdf"]').length, 1)
  assert.equal(ed.querySelector('[data-hn-ui="pdf"]'), v)
  assert.equal(v.previousElementSibling.querySelector('.hn-file')?.getAttribute('data-hn-att'), 'aa11')
  // Deleting the chip removes its viewer.
  v.previousElementSibling.remove()
  ns.hydratePdfs(ed)
  assert.equal(ed.querySelectorAll('[data-hn-ui="pdf"]').length, 0)
  // A pasted/copied viewer never survives the sanitizer.
  assert.equal(ns.sanitizeHtml('<div data-hn-ui="pdf"><span>3 pages</span><button>Hide</button></div><div>x</div>'), '<div>x</div>')
})


// ------------------------------------------------------------------------------------------
// Kept Inbox reports in Notes (contract v2 §4/§7): rendered with real React + react-query in
// jsdom (deps from NOTES_TEST_DEPS or ./harness/node_modules, like the PDF test). The fake REST backend returns the
// shapes captured from the candidate routes (implementation/fixtures/notes.*.json) and
// rejects like Electron's IPC bridge.
const RDeps = {}
try {
  const { createRequire } = await import('node:module')
  const req = createRequire(`${process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'}/`)
  for (const name of ['jsdom', 'react', 'react-dom/client', 'react/jsx-runtime', '@tanstack/react-query']) RDeps[name] = req.resolve(name)
  RDeps.req = req
} catch { /* deps missing: tests below skip */ }
const haveReact = !!RDeps['@tanstack/react-query']
const { createHash } = await import('node:crypto')
const CSV = 'label,value\nwidgets,42\n'
const CSV_SHA = createHash('sha256').update(CSV).digest('hex')
const DIGEST = 'f8cf00af951d91a0630705eea0d4d65acd909ff3c6a4d7e23e97c8bf0a6ae34c'
const IPC = (status, detail) => new Error(status === 404 ? `404: ${JSON.stringify({ detail })}` : `Error invoking remote method 'hermes:api': Error: ${status}: ${JSON.stringify({ detail })}`)
globalThis.__profileListeners = new Set()
// Host-faithful Desktop profile switch (store/profile.ts): the REST scope moves first and
// profile-scoped queries are INVALIDATED (cached data stays until refetched), then plugin
// listeners run.
globalThis.__switchProfile = (p) => {
  if (globalThis.__W) globalThis.__W.activeProfile = p
  for (const qc of clients) void qc.invalidateQueries()
  for (const cb of [...globalThis.__profileListeners]) cb(p)
}

function notesWorld(opts = {}) {
  const now = Date.now() / 1000
  const W = {
    calls: [], notices: [], chats: [], sets: [], submits: 0, draft: null, opened: [], confirms: [],
    health: { ok: true, version: '0.2.3', features: { report_refs: 2, annotations: 1, typed_search: 1, ask_draft: 1, reconcile: 1, store_scoped_holds: 1, search_filters: 1, restricted_refs: 1 }, inbox_bridge: { status: 'ready', bridge_api: 2 } },
    folders: [{ id: 'notes', name: 'Notes', builtin: true }, { id: 'proj', name: 'Project Atlas', parent_id: null }],
    notes: [{ id: 'n1', folder_id: 'notes', title: 'Widgets plan', snippet: 'personal note', tags: [], updated_at: now - 60, rev: 1, attachments: 0 }],
    refs: [{ id: 'r1', kind: 'inbox_report', folder_id: 'notes', ref: { inbox_profile_id: 'p1', item_id: 'i1', content_digest: DIGEST }, pinned: false, created_at: now - 30, updated_at: now - 30, deleted_at: null, rev: 1, phase: 'active', pending: null, annotation: { text: '', rev: 0, updated_at: null } }],
    restricted: [{ id: 'rX', inbox_profile_id: 'p2', code: 'device_not_paired', status: 401 }],
    reportError: null, corrupt: false, searchStatus: { status: 'ok', stores: [{ inbox_profile_id: 'p1', status: 'ok' }] }, purgePending: false, denyWrites: false, annotationOverride: null,
    ...opts
  }
  const ref = (id) => W.refs.find((r) => r.id === id)
  const report = () => ({ id: 'i1', subject: 'Weekly metrics', title: 'Weekly metrics', content_digest: DIGEST, accepted_at: 1795386299052121000, profile_name: 'default',
    sender: { profile_name: 'default' }, job_name: 'Weekly metrics', state: { is_read: false, archived: false, revision: 1 },
    attachments: [{ id: 'a1', filename: 'metrics.csv', mime: 'text/csv', size: CSV.length, sha256: CSV_SHA }],
    body: '# Weekly metrics\n\n| metric | value |\n|---|---|\n| widgets | 42 |\n\nSee [source](https://example.com/s) and [bad](javascript:alert(1)). <script>alert(1)</script> ![p](https://example.com/p.png)',
    edition: { revision: 1, outcome: 'first_run', run_id_source: 'script_declared', run_id_authenticated: false, slot: 'default', notification: { preference: 'every_delivery', outcome: 'not_supported' }, policy: { delivery: 'every_run', notify: 'every_delivery' } } })
  W.rest = async (path, o = {}) => {
    // ctx.rest is routed to the Desktop profile active when the request starts.
    const profile = W.activeProfile || 'default'
    const P = (W.profiles && W.profiles[profile]) || {}
    W.calls.push({ path, opts: JSON.parse(JSON.stringify(o)), profile })
    if (W.hold) await W.hold
    const url = new URL(path, 'http://x')
    const p = url.pathname
    const method = o.method || 'GET'
    let m
    if (p === '/health') return P.health || W.health
    if (p === '/state') return { folders: W.folders, notes: W.notes, smart_folders: [], lock_configured: false, report_refs: (P.refs || W.refs).map((r) => ({ ...r })), report_refs_restricted: P.restricted || W.restricted }
    if (P.reportError && /^\/report-refs\//.test(p)) throw P.reportError
    if (p === '/report-refs/summaries') return { summaries: W.refs.filter((r) => r.phase === 'active').map((r) => ({ id: r.id, available: true, title: 'Weekly metrics', subject: 'Weekly metrics', sender_profile_name: 'default', accepted_at: 1795386299052121000, state: { is_read: false } })), trust: 'untrusted_report_metadata' }
    if (p === '/search') {
      const q = url.searchParams.get('q')
      const folder = url.searchParams.get('folder_id')
      const noteIds = W.notes.filter((n) => n.title.toLowerCase().includes(q) && (!folder || n.folder_id === folder) && !url.searchParams.get('source')).map((n) => n.id)
      const refHits = W.refs.filter((r) => !r.deleted_at && (!folder || r.folder_id === folder)).map((r) => ({ type: 'report_ref', id: r.id, ref: r.ref, matched: ['report'] }))
      return { ids: noteIds, results: [...noteIds.map((id) => ({ type: 'note', id })), ...refHits], report_search: W.searchStatus, report_matches: refHits.length > 0 }
    }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/report$/))) { if (W.reportError) throw W.reportError; return { ref: ref(m[1]), report: report(), render: { format: 'markdown', trust: 'untrusted_report_body', html: false } } }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/attachments\/(\w+)$/))) {
      const data = W.corrupt ? 'label,value\nwidgets,41\n' : CSV
      return { id: m[2], filename: 'metrics.csv', mime: 'text/csv', size: data.length, sha256: CSV_SHA, data_base64: Buffer.from(data).toString('base64'), owner: 'omnia-inbox' }
    }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/annotation$/))) {
      const r = ref(m[1])
      if (W.annotationOverride) { r.annotation = W.annotationOverride; W.annotationOverride = null }
      if (o.body.base_rev !== r.annotation.rev) throw IPC(409, { code: 'stale_annotation', current: r.annotation })
      r.annotation = { text: o.body.text, rev: r.annotation.rev + 1, updated_at: 5 }
      return { ...r }
    }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/restore$/))) { const r = ref(m[1]); r.deleted_at = null; r.rev++; r.folder_id = 'notes'; return { ...r } }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/ask-draft$/))) {
      if (W.askGate) await W.askGate
      const r = ref(m[1])
      return { staged_only: true, send: false, target: { profile: o.body.profile, exists_on_host: true, availability: 'verify_with_client_roster' }, binding: { ...r.ref }, draft: `Question about this Inbox report…${o.body.include_annotation ? '\n\nMy annotation:\n> ' + r.annotation.text : ''}\n\nMy question: `, truncated: false, context_scope: 'this_report_edition_only' }
    }
    if ((m = p.match(/^\/report-refs\/(r\w+)$/))) {
      const r = ref(m[1])
      if (W.denyWrites) throw IPC(403, { code: 'membership_write_denied' })
      if (method === 'PUT') {
        if (o.body.base_rev !== r.rev) throw IPC(409, { code: 'stale_revision', current: r })
        Object.assign(r, 'folder_id' in o.body ? { folder_id: o.body.folder_id } : {}, 'pinned' in o.body ? { pinned: o.body.pinned } : {}, { rev: r.rev + 1 })
        return { ...r }
      }
      if (method === 'DELETE') {
        const base = url.searchParams.get('base_rev')
        if (base === null) throw IPC(428, { code: 'base_rev_required' })
        if (Number(base) !== r.rev) throw IPC(409, { code: 'stale_revision' })
        if (!r.deleted_at) { r.deleted_at = Date.now() / 1000; r.rev++; return { ok: true, permanent: false, ref: { ...r } } }
        if (W.purgePending) { r.phase = 'releasing'; r.pending = 'release_hold'; r.rev++; return { ok: true, id: r.id, permanent: true, hold_released: false, pending: 'release_hold' } }
        W.refs = W.refs.filter((x) => x !== r)
        return { ok: true, id: r.id, permanent: true, hold_released: true }
      }
    }
    throw IPC(404, `unexpected ${method} ${path}`)
  }
  return W
}

let RX = null
async function loadReactPlugin() {
  if (RX) return RX
  const { pathToFileURL } = await import('node:url')
  const fs = await import('node:fs')
  const os = await import('node:os')
  const path = await import('node:path')
  const { JSDOM } = RDeps.req('jsdom')
  const dom = new JSDOM('<!doctype html><html><head></head><body><div id="root"></div></body></html>', { url: 'http://localhost/', pretendToBeVisual: true })
  for (const key of ['window', 'document', 'navigator', 'HTMLElement', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'getComputedStyle', 'DOMParser', 'localStorage', 'requestAnimationFrame', 'cancelAnimationFrame']) {
    Object.defineProperty(globalThis, key, { value: dom.window[key] ?? dom.window, configurable: true, writable: true })
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  globalThis.URL.createObjectURL = () => 'blob:x'
  globalThis.URL.revokeObjectURL = () => {}
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hn-desktop-'))
  const url = (n) => JSON.stringify(pathToFileURL(RDeps[n]).href)
  const sdk = path.join(dir, 'sdk.mjs')
  fs.writeFileSync(sdk, `
    import { jsx } from ${url('react/jsx-runtime')}
    import rq from ${url('@tanstack/react-query')}
    export const useQuery = rq.useQuery, useQueryClient = rq.useQueryClient
    export const ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'nav', PALETTE_AREA = 'palette'
    const W = () => globalThis.__W
    export const host = {
      navigate: () => {}, notify: (n) => W().notices.push(n),
      profiles: { list: async () => ({ profiles: [{ name: 'default' }, { name: 'worker' }] }) },
      // Like the real host, newChat(p) can move the Desktop to profile p (switchOnNewChat).
      newChat: (p) => { W().chats.push(p); if (W().draft === null) W().draft = ''; if (W().switchOnNewChat) globalThis.__switchProfile(p) },
      // switchBeforeListen: the host switched profile after the page rendered but before it subscribed (N4).
      state: { profile: { get: () => W().activeProfile || 'default', listen: (cb) => { if (W().switchBeforeListen) { W().activeProfile = W().switchBeforeListen; W().switchBeforeListen = null } globalThis.__profileListeners.add(cb); return () => globalThis.__profileListeners.delete(cb) } } },
      composer: { getDraft: async () => W().draft, setDraft: async (id, t) => { W().sets.push([id, t]); W().draft = t; return true }, insertText: async () => true, submit: () => { W().submits++; return true }, focus: () => {} }
    }
    export function Button({ children, onClick, disabled, variant }) { return jsx('button', { type: 'button', onClick, disabled, 'data-variant': variant, children }) }
    export function Codicon({ name }) { return jsx('i', { 'data-icon': name }) }
    export function GlyphSpinner() { return jsx('span', { children: '…' }) }
    export function ErrorState({ title, description }) { return jsx('div', { role: 'alert', children: [title, ' ', description] }) }
  `)
  const rewritten = src
    .replace("from '@hermes/plugin-sdk'", `from ${JSON.stringify(pathToFileURL(sdk).href)}`)
    .replace("from 'react/jsx-runtime'", `from ${url('react/jsx-runtime')}`)
    .replace("from 'react'", `from ${url('react')}`)
  const file = path.join(dir, 'plugin.mjs')
  fs.writeFileSync(file, rewritten)
  const mod = await import(pathToFileURL(file).href)
  process.on('exit', () => fs.rmSync(dir, { recursive: true, force: true }))
  RX = { dom, mod, React: RDeps.req('react'), client: RDeps.req('react-dom/client'), rq: RDeps.req('@tanstack/react-query') }
  return RX
}

const live = []
const clients = []
async function mountNotes(W) {
  const { mod, React, client, rq } = await loadReactPlugin()
  globalThis.__W = W
  globalThis.window.confirm = (msg) => { W.confirms.push(msg); return true }
  globalThis.localStorage.clear()
  const regs = []
  const store = new Map()
  mod.default.register({ register: (c) => regs.push(c), rest: W.rest, storage: { get: (k, d) => (store.has(k) ? store.get(k) : d), set: (k, v) => store.set(k, v) }, os: { openExternal: (h) => W.opened.push(h) } })
  // gcTime Infinity: no 5-minute garbage-collection timers keep the test process alive.
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false, refetchOnWindowFocus: false, gcTime: Infinity } } })
  clients.push(qc)
  const route = regs.find((r) => r.id === 'route')
  document.body.innerHTML = '<div id="root"></div>'
  const root = client.createRoot(document.getElementById('root'))
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, route.render())) })
  await settle(60)
  live.push(root)
  return { root, qc }
}
const settle = (ms = 30) => RX.React.act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const q = (sel) => document.querySelector(sel)
const qa = (sel) => [...document.querySelectorAll(sel)]
const btn = (label, scope = document) => [...scope.querySelectorAll('button')].find((b) => b.textContent.trim() === label)
async function press(el) { assert.ok(el, 'element present'); await RX.React.act(async () => { el.click() }); await settle() }
async function setValue(el, value) {
  const w = RX.dom.window
  const proto = el.tagName === 'TEXTAREA' ? w.HTMLTextAreaElement.prototype : el.tagName === 'SELECT' ? w.HTMLSelectElement.prototype : w.HTMLInputElement.prototype
  await RX.React.act(async () => {
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value)
    el.dispatchEvent(new w.Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
  })
  await settle()
}
test.afterEach(async () => {
  while (live.length) { const r = live.pop(); try { await RX.React.act(async () => { r.unmount() }) } catch { /* already gone */ } }
  while (clients.length) clients.pop().clear()
})

test('report helpers: IPC errors, restricted text, rows, search status, filters, alerts', { skip: (!canVm && 'needs --experimental-vm-modules') }, async () => {
  const ns = await load()
  const e = IPC(409, { code: 'inbox_bridge_unavailable', reason: 'counterpart_incompatible' })
  assert.equal(ns.parseRestError(e).status, 409)
  assert.match(ns.reportErrorText(e), /versions do not match/)
  assert.match(ns.reportErrorText(IPC(403, { code: 'membership_write_denied' })), /kept from another profile.*nothing was changed/)
  assert.match(ns.reportErrorText('notes_store_identity_missing'), /nothing was changed/)
  assert.match(ns.restrictedText('device_not_paired'), /^Needs Inbox access/)
  const rows = ns.refRows([{ id: 'r1', folder_id: 'proj', ref: {}, rev: 1, phase: 'releasing', pending: 'release_hold', deleted_at: 3, annotation: { text: 'x' } }], { r1: { available: false, code: 'reader_profile_denied' } })
  assert.equal(rows[0].phase, 'releasing'); assert.equal(rows[0].title, 'Report unavailable'); assert.match(rows[0].meta, /not granted/)
  assert.equal(ns.refRows([{ id: 'r2', ref: {}, annotation: {} }], {})[0].title, 'Report', 'no title until fetched with authorization')
  assert.equal(ns.searchStatusText({ status: 'ok', stores: [{ status: 'ok' }] }), null)
  assert.match(ns.searchStatusText({ status: 'partial', stores: [{ status: 'ok' }, { status: 'unavailable', code: 'reader_profile_denied' }] }), /incomplete.*could not be searched/)
  assert.match(ns.searchStatusText({ status: 'ok', stores: [{ status: 'truncated' }] }), /2,000/)
  // A6: an older Inbox that cannot search archived reports is not a 2,000 cap; refining will not help.
  const older = ns.searchStatusText({ status: 'partial', stores: [{ status: 'truncated', code: 'archived_not_searched' }] })
  assert.match(older, /Inbox plugin is older/)
  assert.match(older, /archived reports were not searched/)
  assert.match(older, /update/i)
  assert.doesNotMatch(older, /2,000|refine/)
  assert.match(ns.searchStatusText({ status: 'unavailable', stores: [{ status: 'unavailable', code: 'device_not_paired' }], code: 'device_not_paired' }), /Only personal notes are shown/)
  assert.equal(ns.searchPath('a b', { folder_id: 'proj', source: '', since: '2026-01-01' }), '/search?q=a%20b&types=true&folder_id=proj&since=2026-01-01')
  assert.equal(ns.hasFilters({ folder_id: '', source: ' ' }), false)
  const lines = ns.editionLines({ revision: 2, outcome: 'correction', run_id_source: 'host_cron', run_id_authenticated: true, notification: { preference: 'never', outcome: 'not_supported' } })
  assert.ok(lines.some(([k, v]) => k === 'Alerts' && /not sent/.test(v)))
  assert.ok(!JSON.stringify(lines).match(/notified/i))
  assert.equal(ns.reportFeatures({ version: '0.2.3' }).enabled, false, 'old backend: no report rows')
  assert.equal(ns.reportFeatures({ features: { report_refs: 2 }, inbox_bridge: { status: 'unavailable', code: 'counterpart_missing' } }).bridgeCode, 'counterpart_missing')
  assert.equal(ns.safeHref('javascript:alert(1)'), null)
})

test('Notes lists personal notes, kept reports and restricted rows distinctly; counts include reports', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  const titles = qa('.hn-row-title').map((n) => n.textContent.trim())
  assert.ok(titles.includes('Widgets plan'))
  assert.ok(titles.includes('Weekly metrics'), titles.join('|'))
  const report = q('.hn-row-report[data-ref-id="r1"]')
  assert.match(report.textContent, /Report/)
  assert.match(report.getAttribute('aria-label'), /^Kept report: Weekly metrics/)
  const restricted = q('.hn-row-restricted[data-ref-id="rX"]')
  assert.match(restricted.textContent, /Needs Inbox access — that Inbox only accepts paired phones/)
  assert.doesNotMatch(restricted.textContent, /Weekly|annotation/i, 'restricted rows leak nothing')
  const all = qa('.hn-folder').find((f) => f.textContent.includes('All Notes'))
  assert.match(all.textContent, /2$/)
  assert.ok(!W.calls.some((c) => /\/report$|\/attachments\//.test(c.path)), 'no report bodies fetched for the list')
  await press(restricted)
  assert.match(q('.hn-report').textContent, /needs Inbox access/)
  assert.equal(btn('Remove from notebook'), undefined, 'no mutations offered on restricted rows')
})

test('report pane renders untrusted Markdown safely with provenance, files and separate annotation', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  const pane = q('.hn-report')
  assert.match(pane.textContent, /From.*default/)
  assert.match(pane.textContent, /Run id declared by the job script \(not verified\)/)
  assert.match(pane.textContent, /alerts are not sent/)
  assert.match(pane.textContent, /Read-only edition f8cf00af951d/)
  const md = q('.hn-md')
  assert.equal(md.querySelectorAll('td').length, 2)
  assert.equal(md.querySelectorAll('script, img, iframe, object').length, 0)
  assert.ok(md.textContent.includes('<script>alert(1)</script>'), 'raw HTML stays text')
  assert.deepEqual(qa('.hn-md a').map((a) => a.getAttribute('href')), ['https://example.com/s', 'https://example.com/p.png'])
  await RX.React.act(async () => { q('.hn-md a').dispatchEvent(new RX.dom.window.MouseEvent('click', { bubbles: true, cancelable: true })) })
  assert.deepEqual(W.opened, ['https://example.com/s'])
  // Folder picker uses full paths; moving sends the revision the user saw.
  const folderSelect = q('.hn-report select[aria-label="Folder"]')
  assert.deepEqual([...folderSelect.options].map((o) => o.textContent), ['Notes', 'Project Atlas'])
  await setValue(folderSelect, 'proj'); await settle(60)
  assert.deepEqual(W.calls.find((c) => c.path === '/report-refs/r1' && c.opts.method === 'PUT').opts.body, { base_rev: 1, folder_id: 'proj' })
  // Files: verified save; corrupted bytes are refused.
  await press(btn('Save copy…')); await settle(40)
  assert.ok(!W.notices.some((n) => n.kind === 'error'), JSON.stringify(W.notices))
  W.corrupt = true
  await press(btn('Save copy…')); await settle(40)
  assert.ok(W.notices.some((n) => n.kind === 'error' && /integrity/.test(n.message)))
})

test('annotation conflict keeps my text and needs an explicit choice', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  const area = () => q('.hn-ann textarea')
  await setValue(area(), 'Ask finance about widgets')
  await press(btn('Save annotation'))
  assert.deepEqual(W.calls.filter((c) => c.path.endsWith('/annotation')).at(-1).opts.body, { base_rev: 0, text: 'Ask finance about widgets' })
  W.annotationOverride = { text: 'Phone edit', rev: 4, updated_at: 9 }
  await setValue(area(), 'Desk edit')
  await press(btn('Save annotation'))
  assert.match(q('.hn-conflict').textContent, /Phone edit/)
  assert.equal(area().value, 'Desk edit')
  assert.equal(W.refs[0].annotation.text, 'Phone edit', 'not overwritten')
  await press(btn('Use their version'))
  assert.equal(area().value, 'Phone edit')
  assert.equal(W.calls.filter((c) => c.path.endsWith('/annotation')).length, 2, 'no silent retry')
})

test('remove → Recently Deleted → permanent removal always sends base_rev; pending release stays visible', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ purgePending: true })
  const { qc } = await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Remove from notebook'))
  assert.ok(W.calls.some((c) => c.path === '/report-refs/r1?base_rev=1' && c.opts.method === 'DELETE'))
  await RX.React.act(async () => { await qc.invalidateQueries() }); await settle(60)
  await press(qa('.hn-folder').find((f) => f.textContent.includes('Recently Deleted')))
  assert.ok(q('.hn-row-report[data-ref-id="r1"]'), 'trashed report listed in Recently Deleted')
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  assert.match(q('.hn-report').textContent, /still in the Inbox/)
  await press(btn('Remove permanently…'))
  assert.match(W.confirms.at(-1), /permanently/)
  assert.ok(W.calls.some((c) => c.path === '/report-refs/r1?base_rev=2' && c.opts.method === 'DELETE'))
  assert.ok(W.notices.some((n) => n.kind === 'warning' && /Removal is pending/.test(n.message)))
  await RX.React.act(async () => { await qc.invalidateQueries() }); await settle(60)
  assert.match(q('.hn-row-report[data-ref-id="r1"]').textContent, /Removal pending/)
  await press(btn('Retry removal'))
  assert.ok(W.calls.some((c) => c.path === '/report-refs/r1?base_rev=3'))
  assert.ok(W.calls.filter((c) => c.opts.method === 'DELETE').every((c) => /base_rev=\d+/.test(c.path)), 'every DELETE carries base_rev')
})

test('typed refusals are non-destructive: membership_write_denied keeps the row and explains', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ denyWrites: true })
  const { qc } = await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Remove from notebook'))
  assert.ok(W.notices.some((n) => n.kind === 'error' && /kept from another profile/.test(n.message)))
  await RX.React.act(async () => { await qc.invalidateQueries() }); await settle(60)
  assert.ok(q('.hn-row-report[data-ref-id="r1"]'), 'row still visible')
  assert.equal(W.calls.filter((c) => c.opts.method === 'DELETE').length, 1, 'no automatic retry')
})

test('typed search uses server filters and shows partial status instead of a false empty', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ searchStatus: { status: 'partial', stores: [{ inbox_profile_id: 'p1', status: 'ok' }, { inbox_profile_id: 'p2', status: 'unavailable', code: 'device_not_paired' }] } })
  await mountNotes(W)
  await setValue(q('.hn-search'), 'widgets'); await settle(350); await settle(80)
  assert.ok(W.calls.some((c) => c.path === '/search?q=widgets&types=true'))
  assert.ok(q('.hn-row-report[data-ref-id="r1"]'), 'report hit listed')
  assert.match(q('.hn-search-status').textContent, /incomplete/)
  await setValue(q('select[aria-label="Folder filter"]'), 'proj'); await settle(80)
  assert.ok(W.calls.some((c) => c.path === '/search?q=widgets&types=true&folder_id=proj'))
  assert.equal(q('.hn-row-report[data-ref-id="r1"]'), null, 'server filter applied (ref is in Notes, not proj)')
  assert.ok(!qa('.hn-row-title').some((n) => n.textContent.includes('Widgets plan')), 'no client-side title union while filtered')
})

test('Ask stages an edition-bound draft for an explicit roster profile; never sends', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  W.refs[0].annotation = { text: 'My note', rev: 1 }
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Ask about this…')); await settle()
  assert.equal(btn('Open chat with draft').disabled, true)
  await setValue(q('[role="dialog"] select'), 'worker')
  await RX.React.act(async () => { q('[role="dialog"] input[type="checkbox"]').click() })
  await press(btn('Open chat with draft')); await settle(450)
  const ask = W.calls.find((c) => c.path === '/report-refs/r1/ask-draft')
  assert.deepEqual(ask.opts.body, { profile: 'worker', content_digest: DIGEST, include_annotation: true })
  assert.deepEqual(W.chats, ['worker'])
  assert.match(W.sets[0][1], /My annotation:/)
  assert.equal(W.submits, 0)
})

test('bridge unavailable and old backends are explicit; old backend shows no report UI', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ reportError: IPC(503, { code: 'inbox_bridge_unavailable', reason: 'counterpart_incompatible' }) })
  W.health.inbox_bridge = { status: 'unavailable', code: 'counterpart_incompatible', bridge_api: null }
  await mountNotes(W)
  assert.match(q('.hn-search-status').textContent, /versions do not match/)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  assert.match(q('.hn-report-error').textContent, /versions do not match/)
  const old = notesWorld()
  old.health = { ok: true, version: '0.2.3' }
  await mountNotes(old)
  assert.equal(q('.hn-row-report'), null)
  assert.ok(qa('.hn-row-title').some((n) => n.textContent.includes('Widgets plan')), 'personal notes unaffected')
})

test('arrow keys move between note and report rows', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  const rows = qa('.hn-scroll .hn-row')
  rows[0].focus()
  await RX.React.act(async () => { rows[0].dispatchEvent(new RX.dom.window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })) })
  assert.equal(document.activeElement, rows[1])
})


test('v2.1: memberships placed by another profile are read-only for a reader grantee', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const ns = await load()
  const rows = [{ id: 'a', placedBy: 'default' }, { id: 'b', placedBy: 'worker' }, { id: 'c', placedBy: null }]
  assert.deepEqual(plain(ns.markReadOnly(rows, { writeAuthority: true, ownerConfigured: true, activeProfile: 'worker' }).map((r) => !!r.readOnly)), [true, false, false])
  assert.deepEqual(plain(ns.markReadOnly(rows, { writeAuthority: true, ownerConfigured: false, activeProfile: 'default' }).map((r) => !!r.readOnly)), [false, false, false], 'store owner may write all')
  const W = notesWorld({ activeProfile: 'worker' })
  W.health.features.membership_write_authority = 1
  W.health.inbox_bridge = { status: 'ready', bridge_api: 2, owner_configured: true, owner_profile_name: 'default', reader_granted: true }
  W.refs[0].placed_by_profile = 'default'
  W.refs[0].annotation = { text: 'Owner annotation', rev: 1 }
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  const pane = q('.hn-report')
  assert.match(pane.textContent, /Kept by default — read-only here/)
  for (const label of ['Remove from notebook', 'Restore', 'Remove permanently…']) assert.equal(btn(label, pane), undefined, label)
  assert.equal(q('.hn-report select[aria-label="Folder"]'), null)
  assert.equal(q('.hn-ann textarea').disabled, true)
  assert.equal(q('.hn-ann textarea').value, 'Owner annotation')
  assert.ok(btn('Ask about this…', pane), 'asking stays available')
})


test('v2.1 error shapes: nested and top-level codes, FastAPI 422 list (backend G5)', { skip: (!canVm && 'needs --experimental-vm-modules') }, async () => {
  const ns = await load()
  assert.equal(ns.parseRestError(new Error(`Error invoking remote method 'hermes:api': Error: 401: {"code":"device_not_paired"}`)).code, 'device_not_paired')
  assert.equal(ns.parseRestError(IPC(403, { code: 'membership_write_denied' })).code, 'membership_write_denied')
  const v = ns.parseRestError(new Error(`Error invoking remote method 'hermes:api': Error: 422: {"detail":[{"type":"int_parsing","loc":["query","base_rev"],"msg":"x"}]}`))
  assert.equal(v.status, 422); assert.equal(v.code, 'request_invalid'); assert.equal(v.detail, null)
  assert.match(ns.reportErrorText(new Error(`Error: 422: {"detail":[{"type":"int_parsing"}]}`)), /not valid.*nothing was changed/)
  for (const c of ['notes_store_identity_missing', 'reference_store_mismatch', 'device_key_not_accepted_on_notes', 'membership_write_denied']) assert.notEqual(ns.reportErrorText(c), c, c)
})

// ---------------------------------------------------------------- desktop fix round 1
// Regression tests for the independent desktop review (desktop-review.md D-1 … D-11).

// sha256 of the `// <shared:desktop-ask v1>` block; the SAME constant is pinned in
// omnia-inbox/desktop/plugin.test.mjs, so the two packaged copies cannot drift (D-10).
const SHARED_BLOCK_SHA256 = '27cfcd3ceea2f5946a5aae562e86061d802f1202a79d47882b2b1aa534ac860e'
// sha256 of the parse trees of MD_PARITY_CORPUS; the SAME constant is pinned in the Inbox suite.
const MD_PARITY_SHA256 = '2491d9482e63e4e4ec913b247e2726cf3361d0bcf8c0d01af63767bbc118d159'
const MD_PARITY_CORPUS = [
  '# Title\n\nPara with **bold**, _em_, ~~gone~~, `code` and [link](https://example.com/a).',
  '| a | b |\n|:--|--:|\n| 1 | 2 |\n| x \\| y | <b>z</b> |',
  '- [x] done\n- [ ] open\n  1. nested\n  2. two\n\n> quote\n> > deeper',
  '```js\nconst x = 1 // <script>\n```\n\n---\n\n<script>alert(1)</script> ![i](https://e.com/i.png) [bad](javascript:alert(1)) <https://e.com/raw> https://e.com/u.',
]

function composerHost({ stash = '', mountAfterPolls = 0, profile = 'default' } = {}) {
  let polls = 0
  let mounted = false
  const listeners = new Set()
  const H = { chats: [], sets: [], inserts: [], submits: 0, profile, polls: () => polls }
  H.switchTo = (p) => { H.profile = p; for (const cb of [...listeners]) cb(p) }
  H.host = {
    newChat: (p) => { H.chats.push(p); H.onNewChat?.(p) },
    notify: () => {},
    state: { profile: { get: () => H.profile, listen: (cb) => { listeners.add(cb); return () => listeners.delete(cb) } } },
    composer: {
      getDraft: async () => { polls++; if (polls > mountAfterPolls) mounted = true; H.onPoll?.(polls); return mounted ? (stash || '') : (stash || null) },
      setDraft: async (id, t) => { if (!mounted) return false; H.sets.push([id, t]); return true },
      insertText: async (id, t, o) => { if (!mounted) return false; H.inserts.push([id, t, o?.mode]); return true },
      submit: () => { H.submits++; return true },
      focus: () => {}
    }
  }
  H.listeners = listeners
  return H
}
const now0 = async () => {}

test('D-2: stageDraft keeps an existing draft and retries until the slow composer mounts; never sends', { skip: !canVm }, async () => {
  // SDK-faithful (sdk/composer.ts): while no surface is mounted getDraft('new') answers from
  // the persisted stash and insertText/setDraft answer false.
  const slow = composerHost({ stash: 'my half-written question', mountAfterPolls: 2 })
  const ns = await load({ sdk: { host: slow.host } })
  assert.deepEqual(plain(await ns.stageDraft('worker', 'REPORT', { wait: now0 })), { ok: true, kept: true })
  assert.deepEqual(slow.inserts, [['new', 'REPORT', 'block']], 'appended below the user draft once mounted')
  assert.deepEqual(slow.sets, [], 'the user draft is never replaced')
  // Bounded: a composer that never mounts gives up after `attempts` polls, still untouched.
  const never = composerHost({ stash: 'mine', mountAfterPolls: 1e9 })
  const ns2 = await load({ sdk: { host: never.host } })
  assert.deepEqual(plain(await ns2.stageDraft('worker', 'REPORT', { wait: now0, attempts: 7 })), { ok: false, reason: 'draft_present' })
  assert.equal(never.polls(), 7)
  assert.deepEqual([never.sets, never.inserts], [[], []])
  // Empty new chat: staged with setDraft after the mount.
  const empty = composerHost({ stash: '', mountAfterPolls: 2 })
  const ns3 = await load({ sdk: { host: empty.host } })
  assert.deepEqual(plain(await ns3.stageDraft('worker', 'REPORT', { wait: now0 })), { ok: true, kept: false })
  assert.deepEqual(empty.sets, [['new', 'REPORT']])
  for (const h of [slow, never, empty]) assert.equal(h.submits, 0)
})

test('D-2: staging stops on a profile move away from the target or a newer staging; the host’s own switch to the target is allowed', { skip: !canVm }, async () => {
  const away = composerHost({ stash: 'mine', mountAfterPolls: 3 })
  away.onPoll = (n) => { if (n === 1) away.switchTo('other') }
  const ns = await load({ sdk: { host: away.host } })
  assert.deepEqual(plain(await ns.stageDraft('worker', 'REPORT', { wait: now0 })), { ok: false, reason: 'cancelled' })
  assert.deepEqual([away.sets, away.inserts, away.submits], [[], [], 0])
  assert.equal(away.listeners.size, 0, 'profile listener released')
  const toTarget = composerHost({ stash: '', mountAfterPolls: 1 })
  toTarget.onNewChat = (p) => toTarget.switchTo(p)
  const ns2 = await load({ sdk: { host: toTarget.host } })
  assert.deepEqual(plain(await ns2.stageDraft('worker', 'REPORT', { wait: now0 })), { ok: true, kept: false })
  const both = composerHost({ stash: '', mountAfterPolls: 0 })
  const ns3 = await load({ sdk: { host: both.host } })
  let release
  const held = new Promise((r) => { release = r })
  const first = ns3.stageDraft('worker', 'FIRST', { wait: () => held })
  const second = await ns3.stageDraft('worker', 'SECOND', { wait: now0 })
  release()
  assert.deepEqual(plain(await first), { ok: false, reason: 'cancelled' }, 'superseded staging places nothing')
  assert.deepEqual(plain(second), { ok: true, kept: false })
  assert.deepEqual(both.sets, [['new', 'SECOND']])
})

test('D-1: Ask fences the ask-draft reply against a Desktop profile switch; nothing is staged', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Ask about this…'))
  await setValue(q('[role="dialog"] select'), 'worker')
  let release
  W.askGate = new Promise((r) => { release = r })
  await press(btn('Open chat with draft'))
  await RX.React.act(async () => { globalThis.__switchProfile('other') })
  release(); await settle(500)
  assert.deepEqual(W.chats, [], 'no chat opened with text read under the previous profile')
  assert.deepEqual(W.sets, [])
  assert.equal(W.submits, 0)
  assert.equal(q('[role="dialog"]'), null, 'the dialog closes on a profile switch')
  assert.ok(W.notices.some((n) => n.kind === 'warning' && /profile changed/i.test(n.message)), JSON.stringify(W.notices))
})

test('D-1: Ask to another profile survives the host switching to that profile', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ switchOnNewChat: true })
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Ask about this…'))
  await setValue(q('[role="dialog"] select'), 'worker')
  await press(btn('Open chat with draft')); await settle(450)
  assert.deepEqual(W.chats, ['worker'])
  assert.equal(W.sets.length, 1, 'staged after the host moved to the target profile')
  assert.equal(W.submits, 0)
})

test('D-5: after a profile switch the previous profile’s report, controls and late metadata never render', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  W.profiles = { worker: { refs: [], restricted: [{ id: 'r1', inbox_profile_id: 'p1', code: 'reader_profile_denied', status: 403 }], reportError: IPC(403, { code: 'reader_profile_denied' }) } }
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  assert.match(q('.hn-report').textContent, /Weekly metrics/)
  assert.ok(btn('Remove from notebook'))
  let release
  W.hold = new Promise((r) => { release = r })
  const before = W.calls.length
  await RX.React.act(async () => { globalThis.__switchProfile('worker') })
  await settle(40)
  assert.doesNotMatch(document.body.textContent, /Weekly metrics/, 'previous profile’s title/body not shown while refetching')
  assert.equal(btn('Remove from notebook'), undefined, 'previous profile’s writable controls not shown')
  assert.equal(q('.hn-report select[aria-label="Folder"]'), null)
  W.hold = null; release(); await settle(120)
  assert.match(q('.hn-report').textContent, /needs Inbox access/)
  assert.doesNotMatch(document.body.textContent, /Weekly metrics/)
  assert.ok(!W.calls.slice(before).some((c) => c.profile === 'worker' && /\/report-refs\/r1\/report$/.test(c.path)), 'no report read as worker for a restricted ref')
  // Back to default: a late reply computed for default renders only under default.
  await RX.React.act(async () => { globalThis.__switchProfile('default') }); await settle(120)
  assert.match(q('.hn-report').textContent, /Weekly metrics/)
})

test('D-6: folder delete confirmation separates trashed reports from ones only moved to Notes; fails closed without confirm', { skip: !canVm }, async () => {
  const rows = [
    { id: 'w1', kind: 'report', folder_id: 'math', deleted_at: null, readOnly: false },
    { id: 'o1', kind: 'report', folder_id: 'algebra', deleted_at: null, readOnly: true, placedBy: 'default' }
  ]
  const h = await sidebarHarness({ reports: { rows, restricted: [{ id: 'rx', code: 'reader_profile_denied' }] } })
  await h.render().find((r) => r.p.name === 'Math').p.onDelete()
  const text = h.confirmations[0]
  assert.match(text, /1 kept report will move to Recently Deleted/)
  assert.match(text, /1 kept report placed by another profile will only move to the Notes folder/)
  assert.match(text, /can’t read are never deleted/)
  assert.doesNotMatch(text, /2 kept reports will move to Recently Deleted/)
  const closed = await sidebarHarness({ noConfirm: true })
  await closed.render().find((r) => r.p.name === 'School').p.onDelete()
  assert.ok(!closed.calls.some((c) => c[0] === '/folders/school'), 'no destructive call without a confirmation API')
})

test('fail closed: permanent removal is not sent when the confirmation API is missing', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  W.refs[0].deleted_at = 5
  await mountNotes(W)
  globalThis.window.confirm = undefined
  await press(qa('.hn-folder').find((f) => f.textContent.includes('Recently Deleted')))
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Remove permanently…'))
  assert.ok(!W.calls.some((c) => c.opts.method === 'DELETE'), 'no DELETE without a confirmation')
})

test('D-7: narrow layout shows one pane with a Back control; keyboard focus returns to the row', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  assert.match(document.getElementById('hermes-notes-style')?.textContent || q('style')?.textContent || '', /@container hn-shell \(max-width: 680px\)/)
  assert.ok(q('.hn-shell > .hn-root'), 'size container wraps the three columns')
  assert.ok(!q('.hn-root').classList.contains('has-detail'))
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  assert.ok(q('.hn-root').classList.contains('has-detail'))
  const back = btn('‹ Back', q('.hn-report'))
  assert.ok(back && back.classList.contains('hn-narrow-only'), 'Back control rendered for narrow widths')
  await press(back); await settle(30)
  assert.equal(q('.hn-report'), null)
  assert.ok(!q('.hn-root').classList.contains('has-detail'))
  assert.equal(document.activeElement, q('.hn-row-report[data-ref-id="r1"]'), 'focus returns to the row that was open')
})

test('D-9: formatted schedule, labelled read-only annotation, accessible task state, title not repeated, dialog focus trap and return', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ activeProfile: 'worker' })
  W.health.features.membership_write_authority = 1
  W.health.inbox_bridge = { status: 'ready', bridge_api: 2, owner_configured: true }
  W.refs[0].placed_by_profile = 'default'
  W.refs[0].annotation = { text: 'Owner note', rev: 1 }
  const ed = { revision: 2, outcome: 'correction', run_id_source: 'host_cron', run_id_authenticated: true, slot: 'default', scheduled_instant: '2026-11-22T06:00:00+00:00', notification: { preference: 'exceptions_only', outcome: 'not_supported' }, policy: { delivery: 'changes_only', notify: 'exceptions_only' } }
  const lines = new Map((await loadReactPlugin()).mod.editionLines(ed))
  assert.doesNotMatch(lines.get('Scheduled for'), /T06:00:00/, 'no raw ISO text')
  assert.match(lines.get('Alerts'), /Exceptions only/)
  assert.doesNotMatch(lines.get('Alerts'), /exceptions_only/)
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  const ann = q('.hn-ann')
  assert.match(ann.getAttribute('aria-label'), /default/)
  assert.doesNotMatch(ann.querySelector('h3').textContent, /^Your annotation$/)
  assert.equal(qa('.hn-report h1, .hn-md h2').filter((h) => h.textContent.trim() === 'Weekly metrics').length, 1, 'report title shown once')
  const opener = btn('Ask about this…')
  opener.focus()
  await press(opener)
  const dialog = q('[role="dialog"]')
  const focusables = [...dialog.querySelectorAll('button:not([disabled]), select, input')]
  focusables.at(-1).focus()
  await RX.React.act(async () => { dialog.dispatchEvent(new RX.dom.window.KeyboardEvent('keydown', { key: 'Tab', bubbles: true })) })
  assert.equal(document.activeElement, focusables[0], 'Tab wraps inside the dialog')
  await RX.React.act(async () => { dialog.dispatchEvent(new RX.dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })) }); await settle()
  assert.equal(q('[role="dialog"]'), null)
  assert.equal(document.activeElement, btn('Ask about this…'), 'focus returns to the opener')
  const { mod } = await loadReactPlugin()
  const host = document.createElement('div')
  const root = RX.client.createRoot(host)
  await RX.React.act(async () => { root.render(RX.React.createElement(mod.ReportMarkdown, { text: '- [x] collected\n- [ ] reviewed' })) })
  assert.deepEqual([...host.querySelectorAll('[role="img"]')].map((n) => n.getAttribute('aria-label')), ['Completed task', 'Open task'])
  await RX.React.act(async () => { root.unmount() })
})

test('D-10: shared helpers match the pinned copy; Markdown parse trees match the Inbox engine; advertised digest required', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const block = src.match(/\/\/ <shared:desktop-ask v1>[\s\S]*?\/\/ <\/shared:desktop-ask>\n/)
  assert.ok(block, 'shared block present')
  assert.equal(createHash('sha256').update(block[0]).digest('hex'), SHARED_BLOCK_SHA256)
  const { mod } = await loadReactPlugin()
  const trees = MD_PARITY_CORPUS.map((t) => ({ blocks: mod.parseMarkdownBlocks(t), inline: mod.parseMarkdownInline(t) }))
  assert.equal(createHash('sha256').update(JSON.stringify(trees)).digest('hex'), MD_PARITY_SHA256)
  const data = { data_base64: Buffer.from(CSV).toString('base64'), size: CSV.length, sha256: CSV_SHA }
  await assert.rejects(mod.verifyReportFile(data, { size: CSV.length }), /integrity/, 'a digest supplied only by the file response is not enough')
  assert.equal((await mod.verifyReportFile(data, { size: CSV.length, sha256: CSV_SHA })).length, CSV.length)
})

test('D-11: contract typed codes have precise text', { skip: !canVm }, async () => {
  const ns = await load()
  assert.match(ns.reportErrorText('membership_attribution_unavailable'), /nothing was changed/)
  assert.match(ns.reportErrorText('json_required'), /nothing was changed/)
})

// ---------------------------------------------------- desktop re-review 1 N1-N4 --

const WORKER_RESTRICTED = { refs: [], restricted: [{ id: 'r1', inbox_profile_id: 'p1', code: 'reader_profile_denied', status: 403 }] }

test('N1: an unsaved annotation draft never crosses a profile switch (cached states)', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  W.profiles = { worker: { refs: W.refs } }
  await mountNotes(W)
  for (const p of ['worker', 'default', 'worker']) { await RX.React.act(async () => { globalThis.__switchProfile(p) }); await settle(80) }
  await press(q('.hn-row-report[data-ref-id="r1"]')); await settle(60)
  await setValue(q('.hn-ann textarea'), 'UNSAVED-DRAFT-TYPED-AS-WORKER')
  await RX.React.act(async () => { globalThis.__switchProfile('default') }); await settle(120)
  assert.ok(q('.hn-ann textarea'), 'the default profile’s report pane is shown')
  assert.ok(!qa('textarea').some((t) => t.value.includes('UNSAVED-DRAFT')), 'the draft typed under worker is not offered under default')
  assert.ok(!W.calls.some((c) => c.path.endsWith('/annotation')), 'nothing saved')
})

test('N3: an old-key report refetch after a profile switch is never sent as the new profile', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  W.profiles = { worker: WORKER_RESTRICTED }
  const { qc } = await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]')); await settle(60)
  await RX.React.act(async () => { globalThis.__switchProfile('worker') }); await settle(80)
  const before = W.calls.length
  await RX.React.act(async () => {
    await qc.refetchQueries({ predicate: (x) => x.queryKey[1] === 'ref-report' && x.queryKey[2] === 'default', type: 'all' }).catch(() => {})
  })
  await settle(60)
  assert.ok(!W.calls.slice(before).some((c) => /\/report-refs\/r1\/report$/.test(c.path)), JSON.stringify(W.calls.slice(before)))
})

test('N4: a profile switch between first render and subscription is still observed', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld({ switchBeforeListen: 'worker' })
  W.profiles = { worker: WORKER_RESTRICTED }
  const { qc } = await mountNotes(W)
  await settle(120)
  const workerState = qc.getQueryCache().findAll().find((x) => x.queryKey[1] === 'state' && x.queryKey.at(-1) === 'worker')
  assert.equal(workerState?.state.status, 'success', 'the page is scoped to the live profile')
  assert.ok(q('.hn-row-restricted[data-ref-id="r1"]'), 'shows the live profile’s view')
  assert.equal(q('.hn-row-report[data-ref-id="r1"]'), null)
})

test('N2: the Ask dialog does not promise to keep unsent text the host abandons', { skip: !haveReact && 'react/jsdom not installed' }, async () => {
  const W = notesWorld()
  await mountNotes(W)
  await press(q('.hn-row-report[data-ref-id="r1"]'))
  await press(btn('Ask about this…'))
  const dialog = q('[role="dialog"]')
  assert.match(dialog.textContent, /Nothing is sent until you press Send/)
  assert.doesNotMatch(dialog.textContent, /your text is kept/)
})
