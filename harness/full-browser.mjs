// End-to-end smoke test: the real plugin.js in real Chrome against the real backend
// (harness/live-backend.py) on a scratch notebook, inside a pane shaped like Hermes Desktop's
// (offset, contain: layout, clipped). Env as in dropdown-browser.mjs plus NOTES_API (backend origin),
// FULL_PLUGIN, FULL_OUT, FULL_ONLY (comma-separated test ids).
import { readFile, writeFile, mkdir, readdir } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import http from 'node:http'
import assert from 'node:assert/strict'
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const deps = process.env.NOTES_TEST_DEPS, desktop = process.env.HERMES_DESKTOP, API = process.env.NOTES_API
const pluginPath = path.resolve(process.env.FULL_PLUGIN || path.join(root, 'desktop/plugin.js')), out = process.env.FULL_OUT
const only = (process.env.FULL_ONLY || '').split(',').filter(Boolean)
await mkdir(out, { recursive: true })
const req = createRequire(deps + '/'), esbuild = req('esbuild'), pw = req('@playwright/test')
const expect = pw.expect.configure({ timeout: 6000 })
const BASE = '/api/plugins/hermes-notes'
const entry = `
import React from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import plugin from ${JSON.stringify(pluginPath)}
import { host } from './dropdown-sdk.mjs'
window.H = { world: { notices: [] }, chats: [] }
host.profiles = { list: async () => ({ profiles: [{ name: 'default' }, { name: 'worker' }] }) }
host.newChat = (p) => { window.H.chats.push({ profile: p, draft: '' }); return Promise.resolve({ ok: true }) }
host.composer = { getDraft: async () => '', setDraft: async (_k, t) => { window.H.chats.at(-1).draft = t; return true }, focus() {} }
const rest = async (p, o = {}) => {
  const init = { method: o.method || 'GET', headers: {} }
  if (o.upload) { const f = new FormData(); f.append('file', new Blob([o.upload.bytes], { type: o.upload.contentType }), o.upload.filename); init.body = f }
  else { init.headers['Content-Type'] = 'application/json'; if (o.body !== undefined) init.body = JSON.stringify(o.body) }
  const r = await fetch('${BASE}' + p, init), text = await r.text()
  if (!r.ok) throw new Error(r.status + ': ' + text)
  return text ? JSON.parse(text) : null
}
const storage = { get: (k, f) => { const s = localStorage.getItem('t:' + k); return s === null ? f : JSON.parse(s) }, set: (k, v) => localStorage.setItem('t:' + k, JSON.stringify(v)) }
const regs = []
plugin.register({ register: (r) => regs.push(r), storage, rest, onDispose() {} })
createRoot(document.getElementById('app')).render(React.createElement(QueryClientProvider, { client: new QueryClient() }, regs.find((r) => r.id === 'route').render()))
`
const bundle = await esbuild.build({ stdin: { contents: entry, resolveDir: path.join(root, 'harness'), loader: 'js' }, write: false, bundle: true, format: 'esm', platform: 'browser', nodePaths: [deps], define: { 'process.env.NODE_ENV': '"production"' }, plugins: [{ name: 'sdk', setup(b) { b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: path.join(root, 'harness/dropdown-sdk.mjs') })) } }] })
const cssDir = path.join(desktop, 'dist/assets'), css = (await readdir(cssDir)).filter((f) => /^(main|entry|sdk)-.*\.css$/.test(f))
const html = `<!doctype html><html data-shell="portal"><head><meta charset="utf-8">${css.map((f) => `<link rel="stylesheet" href="/css/${f}">`).join('')}<link rel="stylesheet" href="/codicon/codicon.css"><style>body{margin:0}#pane{position:absolute;left:380px;top:7px;right:7px;bottom:41px;contain:layout style;overflow:clip}#app{height:100%}</style></head><body><div id="pane"><main id="app"></main></div><script type="module" src="/bundle.js"></script></body></html>`
let down = false
const server = http.createServer(async (q, r) => {
  const u = new URL(q.url, 'http://x')
  try {
    if (u.pathname.startsWith(BASE)) {
      if (down) { r.writeHead(503); r.end('down'); return }
      const chunks = []; for await (const c of q) chunks.push(c)
      const headers = { 'x-fixture-login': 'signed-in' }; if (q.headers['content-type']) headers['content-type'] = q.headers['content-type']
      const a = await fetch(API + q.url, { method: q.method, headers, body: chunks.length ? Buffer.concat(chunks) : undefined })
      r.writeHead(a.status, { 'Content-Type': a.headers.get('content-type') || 'application/json' }); r.end(Buffer.from(await a.arrayBuffer())); return
    }
    const p = u.pathname
    const [type, body] = p === '/' ? ['text/html', html] : p === '/bundle.js' ? ['text/javascript', bundle.outputFiles[0].contents] : p.startsWith('/css/') ? ['text/css', await readFile(path.join(cssDir, path.basename(p)))] : p.startsWith('/codicon/') ? [p.endsWith('.css') ? 'text/css' : 'font/ttf', await readFile(path.join(deps, '@vscode/codicons/dist', path.basename(p)))] : []
    r.writeHead(body ? 200 : 404, { 'Content-Type': type || 'text/plain' }); r.end(body)
  } catch (e) { r.writeHead(502); r.end(String(e)) }
})
await new Promise((ok) => server.listen(0, '127.0.0.1', ok))
const origin = `http://127.0.0.1:${server.address().port}`
const api = async (p, method = 'GET', body) => { const r = await fetch(origin + BASE + p, { method, headers: { 'content-type': 'application/json' }, body: body && JSON.stringify(body) }); const t = await r.text(); if (!r.ok) throw new Error(`${r.status} ${t}`); return t ? JSON.parse(t) : null }
const LINE_START = process.platform === 'darwin' ? 'Meta+ArrowLeft' : 'Home'
const browser = await pw.chromium.launch({ executablePath: process.env.NOTES_CHROME, headless: true, args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] })
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true, permissions: ['clipboard-read', 'clipboard-write', 'microphone'] })
ctx.setDefaultTimeout(5000)
await ctx.route('**/*', (r) => /^(blob|data):/.test(r.request().url()) || new URL(r.request().url()).origin === origin ? r.continue() : r.abort())
const page = await ctx.newPage()
const receipt = { passed: [], failed: [], skipped: [], pageErrors: [], dialogs: [] }
page.on('pageerror', (e) => receipt.pageErrors.push(String(e)))
page.on('dialog', (d) => { receipt.dialogs.push(d.message()); d.accept() })
const row = (t) => page.locator('.hn-scroll .hn-row').filter({ hasText: t }).first()
const folder = (t) => page.locator('.hn-folder').filter({ hasText: t }).first()
const editor = page.locator('.hn-editor'), menu = page.locator('.hn-cmenu')
const load = async () => { await page.goto(origin); await page.locator('.hn-root').waitFor() }
const all = async () => { await folder('All Notes').click() }
const tool = async (label, tb) => { const b = page.locator(`.hn-ed-toolbar [data-tb=${tb}]`); await page.waitForTimeout(150); if (await b.count()) return b.click(); await page.locator('.hn-ed-toolbar').getByRole('button', { name: 'More', exact: true }).click(); await page.locator('.hn-more').getByRole('button', { name: label, exact: true }).click() }
const item = (t) => menu.getByRole('menuitem', { name: t, exact: true })
const saved = async () => { await page.waitForTimeout(800); await expect(page.locator('.hn-sync')).toHaveText(/Saved/) }
const byTitle = async (t) => { const s = await api('/state'); const n = s.notes.find((n) => n.title === t); return n && api('/notes/' + n.id) }
const mk = async (html, folder_id = 'notes') => { const n = await api('/notes', 'POST', { folder_id }); return api('/notes/' + n.id, 'PUT', { html }) }
const placed = async (what) => { // menu fully in the window, on top, near the pointer
  const m = await menu.evaluate((el) => { const r = el.getBoundingClientRect(); let covered = 0; for (let i = 1; i < 8; i++) for (let j = 1; j < 8; j++) { const h = document.elementFromPoint(r.x + r.width * i / 8, r.y + r.height * j / 8); if (!h || !el.contains(h)) covered++ } return { x: r.x, y: r.y, right: r.right, bottom: r.bottom, covered } })
  assert.ok(m.covered === 0 && m.x >= 0 && m.y >= 0 && m.right <= 1440 && m.bottom <= 900, `${what} menu hidden: ${JSON.stringify(m)}`); return m
}
const test = async (id, fn) => {
  if (only.length && !only.includes(id)) return
  if (id.startsWith('reports:') && !(await api('/state')).report_refs?.length) { receipt.skipped.push(id); console.log('SKIP', id, '(no Omnia Inbox)'); return }
  try { await load(); await fn(); receipt.passed.push(id); console.log('PASS', id) }
  catch (e) { receipt.failed.push({ id, error: String(e.stack || e).slice(0, 1500) }); console.log('FAIL', id, String(e).split('\n').slice(0, 6).join(' | ').slice(0, 700)); await page.screenshot({ path: path.join(out, 'fail-' + id.replace(/\W+/g, '_') + '.png') }).catch(() => {}) }
  await page.keyboard.press('Escape').catch(() => {})
}
const newFolder = async (name) => { await page.locator('.hn-foot').getByRole('button', { name: /New Folder/ }).click(); await page.locator('.hn-folder input').waitFor(); await page.keyboard.type(name); await page.keyboard.press('Enter'); await folder(name).waitFor() }

await test('folder: typed name replaces the placeholder, folder opens, new note lands in it', async () => {
  await newFolder('Alpha')
  const f = (await api('/state')).folders.find((f) => /Alpha/.test(f.name)); assert.equal(f.name, 'Alpha')
  await expect(page.locator('.hn-list-name')).toHaveText('Alpha')
  await page.locator('.hn-new-note').first().click(); await editor.waitFor(); await page.keyboard.type('In alpha'); await saved()
  assert.equal((await byTitle('In alpha')).folder_id, f.id)
})
await test('folder: Escape cancels', async () => {
  const n = (await api('/state')).folders.length
  await page.locator('.hn-foot').getByRole('button', { name: /New Folder/ }).click(); await page.locator('.hn-folder input').waitFor(); await page.keyboard.press('Escape'); await page.waitForTimeout(500)
  assert.equal((await api('/state')).folders.length, n)
})
await test('folder menu: opens at the pointer; subfolder, rename, move', async () => {
  await folder('Alpha').click({ button: 'right' }); await placed('folder'); await item('New Subfolder').click()
  await page.keyboard.type('Child'); await page.keyboard.press('Enter'); await expect(page.locator('.hn-list-name')).toHaveText(/Child/)
  const at = async (n) => (await api('/state')).folders.find((f) => f.name === n)
  assert.equal((await at('Child')).parent_id, (await at('Alpha')).id)
  await folder('Child').click({ button: 'right' }); await item('Rename').click(); await page.keyboard.type('Renamed'); await page.keyboard.press('Enter'); await folder('Renamed').waitFor()
  await folder('Renamed').click({ button: 'right' }); await item('Top Level').click(); await page.waitForTimeout(600)
  assert.equal((await at('Renamed')).parent_id, null)
})
await test('editor: every format is applied and saved, survives reload', async () => {
  await all(); await page.locator('.hn-new-note').first().click(); await editor.waitFor(); await editor.click()
  await page.keyboard.type('Formats'); await page.keyboard.press('Enter')
  for (const [style, tag] of [['Heading', 'h2'], ['Subheading', 'h3'], ['Monospaced', 'pre'], ['Body', '']]) { await tool('Paragraph Style…', 'format'); await page.locator('.hn-popover').getByRole('button', { name: style, exact: true }).click(); await page.keyboard.type(style + ' line'); if (tag) await expect(editor.locator(tag)).toContainText(style + ' line'); await page.keyboard.press('Enter'); if (style === 'Monospaced') await page.keyboard.press('Enter') }
  for (const [label, tb, tag] of [['Bold', 'bold', 'b'], ['Italic', 'italic', 'i'], ['Underline', 'underline', 'u'], ['Strikethrough', 'strike', 's,strike']]) { await tool(label, tb); await page.keyboard.type(label + ' '); await tool(label, tb); await expect(editor.locator(tag).first()).toContainText(label) }
  await page.keyboard.press('Enter'); await tool('Numbered List', 'numbers'); await page.keyboard.type('one'); await expect(editor.locator('ol li')).toHaveText('one'); await page.keyboard.press('Enter'); await page.keyboard.press('Enter')
  await tool('Bulleted List', 'bullets'); await page.keyboard.type('dot'); await expect(editor.locator('ul:not(.hn-checklist) li')).toHaveText('dot'); await page.keyboard.press('Enter'); await page.keyboard.press('Enter')
  await tool('Checklist', 'checklist'); await page.keyboard.type('task'); const li = editor.locator('.hn-checklist li').first(); const b = await li.boundingBox(); await page.mouse.click(b.x + 8, b.y + 10); await expect(li).toHaveAttribute('data-checked', 'true')
  await page.keyboard.press('Enter'); await page.keyboard.press('Enter'); await tool('Table', 'table'); await expect(editor.locator('table')).toHaveCount(1)
  await saved(); const n = await byTitle('Formats'); for (const t of ['<h2', '<h3', '<pre', '<b>', '<i>', '<u>', '<ol', '<table', 'data-checked="true"']) assert.ok(n.html.includes(t), 'saved html lacks ' + t)
  await page.reload(); await expect(editor).toContainText('Heading line'); await expect(editor.locator('table')).toHaveCount(1)
})
await test('editor: leaving a Monospaced block', async () => {
  for (const [name, leave] of [['menu', async () => { await page.keyboard.press('Enter'); await tool('Paragraph Style…', 'format'); await page.locator('.hn-popover').getByRole('button', { name: 'Body', exact: true }).click() }], ['blank line', async () => { await page.keyboard.press('Enter'); await page.keyboard.press('Enter') }]]) {
    await all(); await page.locator('.hn-new-note').first().click(); await editor.waitFor(); await page.waitForTimeout(400); await editor.click(); await page.keyboard.type('Mono ' + name); await page.keyboard.press('Enter')
    await tool('Paragraph Style…', 'format'); await page.locator('.hn-popover').getByRole('button', { name: 'Monospaced', exact: true }).click(); await page.keyboard.type('code'); await leave(); await page.keyboard.type('after'); await page.waitForTimeout(100)
    const r = await editor.evaluate((e) => ({ html: e.innerHTML, inside: [...e.querySelectorAll('pre')].some((p) => /after/.test(p.textContent)) })); console.log('  mono', name, JSON.stringify(r))
    if (name === 'menu') { assert.ok(!r.inside, 'Body text still inside the monospaced block'); assert.match(r.html, /<pre>code<\/pre><p>after<\/p>/) }
  }
  // Middle line of a block, split around the caret; then a list started from inside a block.
  const n = await mk('<h1>Split mono</h1><pre>one\ntwo\nthree</pre>'); await page.reload(); await all(); await row('Split mono').click(); await expect(editor.locator('pre')).toHaveCount(1); await editor.locator('pre').click({ position: { x: 20, y: 38 } })
  await tool('Paragraph Style…', 'format'); await page.locator('.hn-popover').getByRole('button', { name: 'Body', exact: true }).click(); await saved(); let h = (await api('/notes/' + n.id)).html; console.log('  split', h); assert.match(h, /<pre>one<\/pre><p>two<\/p><pre>three<\/pre>/)
  await editor.locator('pre').last().click(); await page.keyboard.press('End'); await page.keyboard.press('Enter'); await tool('Checklist', 'checklist'); await page.keyboard.type('todo'); await saved(); h = (await api('/notes/' + n.id)).html; console.log('  list', h); assert.ok(!/<pre>(?:(?!<\/pre>).)*<ul/.test(h), 'list inside monospaced block'); assert.match(h, /hn-checklist.*todo/)
})
await test('editor: bullets and checklist next to each other stay separate', async () => {
  for (const [a, b] of [['bullets', 'checklist'], ['checklist', 'bullets']]) {
    await all(); await page.locator('.hn-new-note').first().click(); await editor.waitFor(); await page.waitForTimeout(400); await editor.click(); await page.keyboard.type('Lists ' + a); await page.keyboard.press('Enter')
    const label = { bullets: 'Bulleted List', checklist: 'Checklist' }
    await tool(label[a], a); await page.keyboard.type('first'); await page.keyboard.press('Enter'); await page.keyboard.press('Enter'); await tool(label[b], b); await page.keyboard.type('second'); await page.keyboard.press('Enter'); await page.keyboard.type('third'); await page.waitForTimeout(100)
    const got = await editor.evaluate((e) => [...e.querySelectorAll('li')].map((li) => [li.textContent, li.parentElement.classList.contains('hn-checklist')])); console.log('  lists', a, JSON.stringify(got))
    assert.deepEqual(got, [['first', a === 'checklist'], ['second', b === 'checklist'], ['third', b === 'checklist']])
  }
})
await test('editor: typed text keeps words, undo works, highlight toggles', async () => {
  await mk('<h1>Undo note</h1><div>keep me</div>'); await page.reload(); await row('Undo note').click(); await editor.getByText('keep me').click(); await page.keyboard.press('End'); await page.keyboard.type(' plus')
  await page.keyboard.press('ControlOrMeta+z'); await expect(editor).not.toContainText('keep me plus')
  await editor.getByText('keep me').selectText(); await tool('Highlight', 'highlight'); await expect(editor.locator('mark')).toHaveText('keep me')
})
await test('note menu: opens at the pointer near every edge', async () => {
  for (let i = 0; i < 25; i++) await mk(`<h1>Filler ${i}</h1><div>x</div>`)
  await page.reload(); const rows = page.locator('.hn-scroll .hn-row'); await rows.nth(20).waitFor()
  for (const i of [0, 3]) { const b = await rows.nth(i).boundingBox(); const x = b.x + 30, y = b.y + 15; await page.mouse.click(x, y, { button: 'right' }); const m = await placed('note'); assert.ok(Math.abs(m.x - x) < 3, `menu x ${m.x}, clicked ${x}`); assert.ok(m.y <= y + 2 && m.bottom >= y - 2, 'menu near pointer vertically'); if (!i) await page.screenshot({ path: path.join(out, 'note-menu.png') }); await page.keyboard.press('Escape'); await expect(menu).toHaveCount(0) }
  await rows.nth(2).click({ button: 'right' }); await rows.nth(4).click({ button: 'right' }); await placed('second'); await page.mouse.click(1200, 700); await expect(menu).toHaveCount(0)
})
await test('note menu: pin, duplicate, move, delete', async () => {
  await mk('<h1>Menu note</h1><div>x</div>'); await page.reload()
  const pick = async (t) => { await row('Menu note').click({ button: 'right' }); await item(t).click(); await page.waitForTimeout(700) }
  await pick('Pin Note'); assert.equal((await byTitle('Menu note')).pinned, true); await pick('Unpin Note'); await pick('Duplicate Note')
  assert.equal((await api('/state')).notes.filter((n) => /Menu note/.test(n.title)).length, 2)
  await row('Menu note').click({ button: 'right' }); const moved = item('Alpha'); await moved.click(); await page.waitForTimeout(700)
  await pick('Delete'); assert.ok((await api('/state')).notes.some((n) => /Menu note/.test(n.title) && n.deleted_at))
})
await test('drag a note onto a folder', async () => {
  const n = await mk('<h1>Drag me</h1><div>x</div>'); await page.reload(); await row('Drag me').dragTo(folder('Renamed')); await page.waitForTimeout(700)
  assert.equal((await api('/notes/' + n.id)).folder_id, (await api('/state')).folders.find((f) => f.name === 'Renamed').id)
})
await test('bulk select: move and delete', async () => {
  const a = await mk('<h1>Bulk A</h1>'), b = await mk('<h1>Bulk B</h1>'); await page.reload(); await all()
  await page.getByRole('button', { name: 'Select', exact: true }).click(); await row('Bulk A').click(); await row('Bulk B').click()
  await expect(page.locator('.hn-bulk-count')).toContainText('2'); const target = (await api('/state')).folders.find((f) => f.name === 'Alpha').id
  await page.locator('.hn-bulk select').selectOption(target); await page.locator('.hn-bulk').getByRole('button', { name: 'Move', exact: true }).click(); await page.getByRole('button', { name: 'Move notes' }).click(); await page.waitForTimeout(1500)
  assert.deepEqual([(await api('/notes/' + a.id)).folder_id, (await api('/notes/' + b.id)).folder_id], [target, target])
  await page.reload(); await all(); await page.getByRole('button', { name: 'Select', exact: true }).click(); await row('Bulk A').click(); await row('Bulk B').click()
  await page.locator('.hn-bulk').getByRole('button', { name: 'Move selected notes to Recently Deleted' }).click(); await page.getByRole('button', { name: 'Move to Recently Deleted', exact: true }).click(); await page.waitForTimeout(1500)
  assert.ok((await api('/notes/' + a.id)).deleted_at && (await api('/notes/' + b.id)).deleted_at)
})
await test('sort and view switches', async () => {
  await all(); const titles = () => page.locator('.hn-scroll .hn-row-title').allTextContents()
  await page.getByLabel('Order').selectOption('title-asc'); await page.waitForTimeout(300); const t = (await titles()).filter((x) => /^Filler/.test(x)); assert.deepEqual(t, [...t].sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' })))
  for (const v of ['compact', 'gallery', 'standard']) { await page.getByLabel('List view').selectOption(v); await expect(page.locator('.hn-notelist.is-' + v)).toHaveCount(1) }
  await page.getByLabel('Order').selectOption('desc')
})
await test('search with folder and date filters', async () => {
  await mk('<h1>Needle</h1><div>zebra text</div>'); await page.reload(); await page.locator('.hn-root > .hn-col .hn-search').first().fill('zebra'); await expect(page.locator('.hn-scroll .hn-row')).toHaveCount(1); await expect(row('Needle')).toBeVisible()
  if (!(await api('/state')).report_refs?.length) { await expect(page.getByLabel('Folder filter')).toHaveCount(0); return } // filters come with Omnia Inbox
  await page.getByLabel('Folder filter').selectOption({ label: 'Alpha' }); await expect(page.locator('.hn-scroll .hn-row')).toHaveCount(0); await page.getByLabel('Folder filter').selectOption('')
  await page.getByLabel('From date').fill('2099-01-01'); await expect(page.locator('.hn-scroll .hn-row')).toHaveCount(0)
  await page.getByLabel('From date').fill(''); await expect(page.locator('.hn-scroll .hn-row')).toHaveCount(1)
})
await test('shortcuts and labels match this computer', async () => {
  const mac = process.platform === 'darwin', mod = mac ? '⌘' : 'Ctrl+'
  await mk('<h1>Keys note</h1><div>plain words</div>'); await page.reload(); await all(); await row('Keys note').click(); await editor.getByText('plain words').selectText()
  await page.keyboard.press('ControlOrMeta+b'); await expect(editor.locator('b')).toHaveText('plain words')
  await page.keyboard.press('ControlOrMeta+Shift+l'); await expect(editor.locator('.hn-checklist li')).toHaveCount(1); await saved()
  const titles = await page.locator('.hn-root [title]').evaluateAll((els) => els.map((e) => e.title)); assert.ok(titles.some((t) => t.includes(`New Note (${mod}N)`)), titles.join(' | '))
  if (!mac) assert.deepEqual(titles.filter((t) => /[⌘⌥⇧]/.test(t)), [])
  const n = (await api('/state')).notes.length; await page.keyboard.press('ControlOrMeta+n'); await expect.poll(async () => (await api('/state')).notes.length).toBe(n + 1)
})
await test('find in note', async () => { await all(); await row('Formats').click(); await expect(editor).toContainText('Heading line'); await editor.click(); await page.keyboard.press('ControlOrMeta+f'); await page.getByLabel('Find in note', { exact: true }).fill('line'); await expect(page.locator('.hn-find-count')).toHaveText(/1 of 5/); await page.keyboard.press('Enter'); await expect(page.locator('.hn-find-count')).toHaveText(/2 of 5/) })
await test('share: copy, export, new session', async () => {
  await all(); await row('Formats').click(); await expect(editor).toContainText('Heading line')
  const share = async (t) => { await tool('Share / Export…', 'share'); await page.locator('.hn-popover').getByRole('button', { name: t }).click() }
  await share('Copy as Markdown'); await page.waitForTimeout(300); const md = await page.evaluate(() => navigator.clipboard.readText()); assert.match(md, /## Heading line/); assert.match(md, /\*\*Bold/); assert.match(md, /- \[x\] task/)
  await share('Copy as Plain Text'); await page.waitForTimeout(300); assert.match(await page.evaluate(() => navigator.clipboard.readText()), /Heading line/)
  for (const [t, ext] of [['Export Markdown (.md)', '.md'], ['Export HTML with Images', '.html']]) { const d = page.waitForEvent('download'); await share(t); assert.ok((await d).suggestedFilename().endsWith(ext)) }
  await share('New Session with Note'); await expect.poll(() => page.evaluate(() => window.H.chats.at(-1)?.draft || '')).toMatch(/Heading line/)
})
await test('attachments: image, PDF, file, browser, viewer', async () => {
  const n = await mk('<h1>Files note</h1><div>x</div>'); await page.reload(); await row('Files note').click(); await editor.getByText('x', { exact: true }).click()
  await page.locator('.hn-ed-toolbar input[type=file]').setInputFiles([path.join(out, 'img.png'), path.join(out, 'doc.pdf'), path.join(out, 'plain.txt')])
  await expect(editor.locator('img').first()).toBeVisible(); await expect(editor.locator('.hn-file')).toHaveCount(2); await expect(editor.locator('.hn-pdf img')).toHaveCount(1); await saved()
  assert.equal((await api('/notes/' + n.id)).attachments?.length ?? (await api('/state')).notes.find((x) => x.id === n.id).attachments, 3)
  await editor.locator(':scope > img, div:not(.hn-pdf-page) > img').first().click(); await expect(page.locator('.hn-lightbox')).toBeVisible(); await page.keyboard.press('Escape'); await expect(page.locator('.hn-lightbox')).toHaveCount(0)
  await folder('Attachments').click(); await expect(page.locator('.hn-grid-item')).toHaveCount(1); await expect(page.locator('.hn-root')).toContainText('plain.txt')
})
await test('attachments: a file added mid-line is kept, and the line is not split', async () => {
  for (const [name, html, sel] of [['line', '<div>alpha omega</div><div>next</div>', 'div'], ['checklist', '<ul class="hn-checklist"><li data-checked="false">alpha omega</li><li data-checked="false">two</li></ul>', 'li'], ['mono', '<pre>alpha omega</pre>', 'pre']]) {
    const n = await mk(`<h1>Mid ${name}</h1>${html}`); await page.reload(); await all(); await row('Mid ' + name).click(); await editor.getByText('alpha omega').click(); await page.keyboard.press(LINE_START); for (let i = 0; i < 5; i++) await page.keyboard.press('ArrowRight')
    await page.locator('.hn-ed-toolbar input[type=file]').setInputFiles([path.join(out, 'plain.txt'), path.join(out, 'doc.pdf'), path.join(out, 'img.png')])
    await expect(editor.locator('.hn-file')).toHaveCount(2); await expect(editor.locator('.hn-pdf img')).toHaveCount(1); await expect(editor.locator('img[data-hn-att]').first()).toBeVisible(); await saved()
    assert.equal((await api('/state')).notes.find((x) => x.id === n.id).attachments, 3, name); await expect(editor.locator(sel).filter({ hasText: 'alpha omega' }).first()).toBeVisible()
    await page.reload(); await expect(editor.locator('.hn-file')).toHaveCount(2)
  }
})
await test('recording: real recorder saves a playable attachment; dictation lands at the cursor', async () => {
  const pick = async (m) => { await page.getByRole('button', { name: 'Record', exact: true }).click(); await page.locator('.hn-recmenu').getByRole('menuitem', { name: m, exact: true }).click(); await expect(page.locator('.hn-rec')).toBeVisible() }
  const strip = (n) => page.locator('.hn-rec').getByRole('button', { name: n, exact: true })
  const n = await mk('<h1>Rec note</h1><div>start end</div>'); await page.reload(); await all(); await row('Rec note').click(); await editor.getByText('start end').click(); await page.keyboard.press('End')
  const atts = async () => (await api('/state')).notes.find((x) => x.id === n.id).attachments
  await pick('Record Audio'); await page.waitForTimeout(2500); await strip('Stop').click(); await expect(editor.locator('.hn-audio')).toHaveCount(1); await saved(); assert.equal(await atts(), 1)
  const id = await editor.locator('.hn-audio').getAttribute('data-hn-att'), att = await api('/attachments/' + id)
  assert.match(att.content_type || att.filename, /webm|ogg|mp4|m4a/)
  const secs = await page.evaluate(async (b64) => { const c = new AudioContext(); const a = await c.decodeAudioData(Uint8Array.from(atob(b64), (x) => x.charCodeAt(0)).buffer); return a.duration }, att.data); assert.ok(secs > 1 && secs < 5, // the simulated microphone runs slow in Linux containers
     `decoded ${secs}s`)
  await editor.getByText('start end').click(); await page.keyboard.press(LINE_START); await pick('Dictate'); await page.evaluate(() => { VOICE.partial('hello') }); await expect(page.locator('.hn-rec')).toContainText('hello'); await strip('Stop').click(); await page.evaluate(() => VOICE.settle('Hello there')); await expect(page.locator('.hn-rec')).toHaveCount(0); await saved()
  assert.match((await api('/notes/' + n.id)).html, /<div>Hello there start end<\/div>/); assert.equal(await atts(), 1)
  await pick('Record + Transcribe'); await page.waitForTimeout(1500); await strip('Stop').click(); await page.evaluate(() => VOICE.settle('Both words')); await expect(editor.locator('.hn-audio')).toHaveCount(2); await saved(); assert.match((await api('/notes/' + n.id)).html, /Both words/); assert.equal(await atts(), 2)
  await pick('Record Audio'); await page.waitForTimeout(1200); await strip('Discard').click(); await page.waitForTimeout(1200); assert.equal(await atts(), 2); assert.equal(await page.evaluate(() => VOICE.chat.length), 0)
})
await test('tags and smart folders', async () => {
  await mk('<h1>Tagged</h1><div>#work item</div>'); await page.reload(); await page.locator('.hn-tag', { hasText: '#work' }).click(); await expect(page.locator('.hn-scroll .hn-row')).toHaveCount(1)
  await page.locator('.hn-foot').getByRole('button', { name: /Smart/ }).click(); const d = page.locator('.hn-modal'); await d.getByPlaceholder('Name').fill('Work smart'); await d.getByPlaceholder('#work #ideas').fill('#work'); await d.getByRole('button', { name: 'Create' }).click()
  await expect(page.locator('.hn-list-name')).toHaveText('Work smart'); await expect(page.locator('.hn-scroll .hn-row')).toHaveCount(1)
  await folder('Work smart').dblclick(); await d.getByPlaceholder('Name').fill('Work two'); await d.getByRole('button', { name: 'Save' }).click(); await folder('Work two').waitFor()
  await folder('Work two').click({ button: 'right' }); await placed('smart folder'); await item('Delete').click(); await expect(folder('Work two')).toHaveCount(0)
})
await test('lock: set password, sealed after reload, wrong and right password, remove', async () => {
  const n = await mk('<h1>Secret</h1><div>hidden words</div>'); await page.reload(); await row('Secret').click(); await tool('Lock Note', 'lock'); const d = page.locator('.hn-modal')
  await d.getByPlaceholder('Password').fill('pass1234'); await d.getByPlaceholder('Verify').fill('pass1234'); await d.getByRole('button', { name: 'Set Password' }).click(); await expect(d).toHaveCount(0, { timeout: 15000 }); await page.waitForTimeout(1200)
  const s = await api('/notes/' + n.id); assert.ok(s.locked); assert.ok(!JSON.stringify(s).includes('hidden words'), 'text left unencrypted')
  await page.reload(); await expect(page.locator('.hn-locked')).toBeVisible(); await page.getByRole('button', { name: 'Enter Password…' }).click(); await d.getByPlaceholder('Password').fill('nope'); await d.getByRole('button', { name: 'Unlock' }).click(); await expect(d).toContainText(/password|incorrect|wrong/i, { timeout: 15000 }); await page.waitForTimeout(1500)
  await d.getByPlaceholder('Password').fill('pass1234'); await d.getByRole('button', { name: 'Unlock' }).click(); await expect(editor).toContainText('hidden words', { timeout: 15000 })
  await tool('Remove Lock', 'lock'); await page.waitForTimeout(1500); assert.ok(!(await api('/notes/' + n.id)).locked)
})
await test('trash: delete, recover, delete permanently', async () => {
  const n = await mk('<h1>Trash me</h1><div>x</div>'); await page.reload(); await row('Trash me').click(); await tool('Delete Note', 'trash'); await page.waitForTimeout(600); assert.ok((await api('/notes/' + n.id)).deleted_at)
  await folder('Recently Deleted').click(); await row('Trash me').click(); await page.getByRole('button', { name: 'Recover', exact: true }).click(); await page.waitForTimeout(700); assert.ok(!(await api('/notes/' + n.id)).deleted_at)
  await api('/notes/' + n.id, 'DELETE'); await page.reload(); await folder('Recently Deleted').click(); await row('Trash me').click({ button: 'right' }); await placed('deleted note'); await item('Delete Permanently').click(); await page.waitForTimeout(700); await assert.rejects(api('/notes/' + n.id), /404/)
})
await test('reports: open, annotate, ask, pin, move, remove, restore', async () => {
  await folder('Reports').click(); await row('Weekly metrics').click(); await expect(page.locator('.hn-report')).toContainText('widgets')
  const ann = page.locator('.hn-ann textarea'); await ann.fill('my remark'); await page.locator('.hn-ann').getByRole('button', { name: /Save/ }).click(); await page.waitForTimeout(700); assert.equal((await api('/state')).report_refs.filter((r) => r.annotation.text === 'my remark').length, 1)
  await page.locator('.hn-report').getByRole('button', { name: /Ask/ }).first().click(); const d = page.getByRole('dialog', { name: 'Ask about this report' }); await expect(d.getByLabel('Profile')).toBeVisible(); await page.screenshot({ path: path.join(out, 'ask-report.png') })
  const solid = await d.evaluate((e) => { const c = new OffscreenCanvas(1, 1).getContext('2d'); c.fillStyle = getComputedStyle(e).backgroundColor; c.fillRect(0, 0, 1, 1); return c.getImageData(0, 0, 1, 1).data[3] }); assert.equal(solid, 255)
  await d.getByLabel('Profile').selectOption('default'); await d.getByRole('button', { name: 'Open chat with draft' }).click(); await expect.poll(() => page.evaluate(() => window.H.chats.at(-1)?.draft || '')).toMatch(/widgets/)
  const pick = async (t) => { await row('Weekly metrics').click({ button: 'right' }); await placed('report'); await item(t).click(); await page.waitForTimeout(800) }
  const ref = async () => (await api('/state')).report_refs.find((r) => r.annotation.text === 'my remark')
  await pick('Pin Report'); assert.equal((await ref()).pinned, true); await pick('Alpha'); assert.equal((await ref()).folder_id, (await api('/state')).folders.find((f) => f.name === 'Alpha').id)
  await pick('Remove from Notebook'); assert.ok((await ref()).deleted_at); await folder('Recently Deleted').click(); await pick('Restore to Notebook'); assert.ok(!(await ref()).deleted_at)
})
await test('Ask AI places a draft in a new chat', async () => {
  await all(); await row('Formats').click(); await expect(editor).toContainText('Heading line'); await page.locator('.hn-ask').click(); const d = page.getByRole('dialog', { name: 'Ask AI' }); await d.getByLabel('Action').selectOption({ index: 1 }); await d.getByRole('checkbox').check(); await d.getByRole('button', { name: /Open chat|New chat|chat/i }).first().click(); await expect.poll(() => page.evaluate(() => window.H.chats.at(-1)?.draft || '')).toMatch(/Heading line/)
})
await test('edits from another device: idle note updates, typing is never lost', async () => {
  const n = await mk('<h1>Shared</h1><div>v1</div>'); await page.reload(); await row('Shared').click(); await expect(editor).toContainText('v1')
  await api('/notes/' + n.id, 'PUT', { html: '<h1>Shared</h1><div>v2 remote</div>' }); await expect(editor).toContainText('v2 remote', { timeout: 15000 })
  await editor.getByText('v2 remote').click(); await page.keyboard.press('End'); down = true; await page.keyboard.type(' LOCAL'); await page.waitForTimeout(1500); down = false
  await api('/notes/' + n.id, 'PUT', { html: '<h1>Shared</h1><div>v3 remote</div>' }); await page.waitForTimeout(12000)
  const texts = []; for (const x of (await api('/state')).notes.filter((x) => /Shared|Conflicted copy/.test(x.title))) texts.push((await api('/notes/' + x.id)).html); assert.ok(texts.some((t) => t.includes('LOCAL')), 'local typing lost'); assert.ok(texts.some((t) => t.includes('v3 remote')), 'remote edit lost')
})
await test('backend outage: warning shown, text kept and saved after', async () => {
  await mk('<h1>Outage</h1><div>start</div>'); await page.reload(); await row('Outage').click(); await editor.getByText('start').click(); await page.keyboard.press('End'); down = true; await page.keyboard.type(' offline words')
  await expect(page.locator('.hn-banner')).toContainText('kept on this device', { timeout: 10000 }); down = false; await page.getByRole('button', { name: 'Retry now' }).click(); await expect.poll(async () => (await byTitle('Outage')).html, { timeout: 10000 }).toContain('offline words')
})
await test('layout: hide folders, focus mode, narrow pane back button', async () => {
  await all(); await row('Formats').click(); await page.getByRole('button', { name: 'Hide folders' }).click(); await expect(folder('All Notes')).toBeHidden(); await page.getByRole('button', { name: 'Show folders' }).click(); await expect(folder('All Notes')).toBeVisible()
  await page.getByRole('button', { name: 'Focus on note' }).click(); await expect(page.locator('.hn-root.is-focus')).toHaveCount(1); await page.getByRole('button', { name: 'Exit Focus' }).click(); await expect(page.locator('.hn-root.is-focus')).toHaveCount(0)
  await page.setViewportSize({ width: 980, height: 800 }); await page.getByRole('button', { name: '‹ Back' }).click(); await expect(row('Formats')).toBeVisible(); await page.setViewportSize({ width: 1440, height: 900 })
})
await test('folder delete sends its notes to Recently Deleted', async () => {
  const f = (await api('/state')).folders.find((f) => f.name === 'Renamed'); const n = await mk('<h1>In doomed</h1>', f.id); await page.reload(); await folder('Renamed').click({ button: 'right' }); await item('Delete').click(); await page.waitForTimeout(800); assert.ok((await api('/notes/' + n.id)).deleted_at); await expect(folder('Renamed')).toHaveCount(0)
})
receipt.notices = await page.evaluate(() => window.H.world.notices)
await browser.close(); server.close()
await writeFile(path.join(out, 'results.json'), JSON.stringify(receipt, null, 1))
console.log(`${receipt.passed.length} passed, ${receipt.failed.length} failed, ${receipt.skipped.length} skipped, page errors ${receipt.pageErrors.length}`, receipt.pageErrors.slice(0, 3))
process.exitCode = receipt.failed.length || receipt.pageErrors.length ? 1 : 0
