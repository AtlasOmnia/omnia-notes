// Dropdown visibility check: the real plugin.js under Hermes Desktop's REAL compiled CSS and built-in
// themes (the older harness page invents --popover, which the host never defines, and so hid
// see-through menus). Synthetic notes only; every non-loopback request is aborted.
// Env: NOTES_TEST_DEPS, NOTES_CHROME, HERMES_DESKTOP (apps/desktop), DROPDOWN_PLUGIN, DROPDOWN_OUT,
//      DROPDOWN_QUICK=1 (two themes only).
import { readFile, writeFile, mkdir, readdir } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import http from 'node:http'
import { createHash } from 'node:crypto'
import { NOW } from './fixtures.mjs'
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const deps = process.env.NOTES_TEST_DEPS, desktop = process.env.HERMES_DESKTOP
const pluginPath = path.resolve(process.env.DROPDOWN_PLUGIN || path.join(root, 'desktop/plugin.js'))
const out = process.env.DROPDOWN_OUT
await mkdir(out, { recursive: true })
const req = createRequire(deps + '/'), esbuild = req('esbuild'), { chromium } = req('@playwright/test')
const entry = `
import React from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import plugin from ${JSON.stringify(pluginPath)}
import { createWorld } from './fixtures.mjs'
const world = createWorld()
const long = Array.from({length: 60}, (_, i) => '<div>Line ' + i + ' MMMM dense note text sits behind every menu WWWW #### so any see-through surface shows it plainly, edge to edge.</div>').join('')
for (const n of world.data.notes) n.html = '<h1>' + n.title + '</h1>' + long
for (let i = 0; i < 14; i++) world.data.folders.push({ id: 'x' + i, name: 'Folder number ' + i, parent_id: null })
for (let i = 0; i < 14; i++) world.data.notes.push({ ...world.data.notes[2], id: 'n' + i, title: 'Extra note ' + i, folder_id: 'x1' })
const storage = { get: (k, f) => { const s = localStorage.getItem('t:' + k); return s === null ? f : JSON.parse(s) }, set: (k, v) => localStorage.setItem('t:' + k, JSON.stringify(v)) }
window.H = { world }
const regs = []
plugin.register({ register: (r) => regs.push(r), storage, rest: world.rest, onDispose() {} })
const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('app')).render(React.createElement(QueryClientProvider, { client: qc }, regs.find((r) => r.id === 'route').render()))
`
const bundle = await esbuild.build({ stdin: { contents: entry, resolveDir: path.join(root, 'harness'), loader: 'js' }, write: false, bundle: true, format: 'esm', platform: 'browser', nodePaths: [deps], define: { 'process.env.NODE_ENV': '"production"' }, plugins: [{ name: 'sdk', setup(b) { b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: path.join(root, 'harness/dropdown-sdk.mjs') })) } }] })
const themeBundle = await esbuild.build({ stdin: { contents: `export { BUILTIN_THEMES } from './src/themes/presets'`, resolveDir: desktop, loader: 'ts' }, write: false, bundle: true, format: 'esm', platform: 'browser' })
const { BUILTIN_THEMES } = await import('data:text/javascript;base64,' + Buffer.from(themeBundle.outputFiles[0].contents).toString('base64'))
const cssDir = path.join(desktop, 'dist/assets')
const cssFiles = (await readdir(cssDir)).filter((f) => /^(main|entry|sdk)-.*\.css$/.test(f))
const html = `<!doctype html><html><head><meta charset="utf-8">${cssFiles.map((f) => `<link rel="stylesheet" href="/css/${f}">`).join('')}<link rel="stylesheet" href="/codicon/codicon.css"><style>body{margin:0;background:var(--ui-chat-surface-background)}#app{height:100vh}</style></head><body><main id="app"></main><script type="module" src="/bundle.js"></script></body></html>`
const server = http.createServer(async (q, r) => {
  const p = new URL(q.url, 'http://x').pathname
  try {
    const [type, body] = p === '/' ? ['text/html', html] : p === '/bundle.js' ? ['text/javascript', bundle.outputFiles[0].contents]
      : p.startsWith('/css/') ? ['text/css', await readFile(path.join(cssDir, path.basename(p)))]
      : p.startsWith('/codicon/') ? [p.endsWith('.css') ? 'text/css' : 'font/ttf', await readFile(path.join(deps, '@vscode/codicons/dist', path.basename(p)))] : []
    r.writeHead(body ? 200 : 404, { 'Content-Type': type || 'text/plain' }); r.end(body)
  } catch { r.writeHead(404); r.end() }
})
await new Promise((ok) => server.listen(0, '127.0.0.1', ok))
const origin = `http://127.0.0.1:${server.address().port}`
// Same seeds and mixes as src/themes/context.tsx applyTheme().
const vars = (c, dark) => ({
  '--theme-foreground': c.foreground, '--theme-primary': c.primary, '--theme-secondary': c.secondary, '--theme-accent-soft': c.accent,
  '--theme-midground': c.midground ?? c.ring, '--theme-warm': c.primary, '--theme-background-seed': c.background,
  '--theme-sidebar-seed': c.sidebarBackground ?? c.background, '--theme-card-seed': c.card, '--theme-elevated-seed': c.popover,
  '--theme-bubble-seed': c.userBubble ?? c.popover, '--theme-mix-chrome': dark ? '74%' : '92%', '--theme-mix-sidebar': '100%',
  '--theme-mix-card': dark ? '38%' : '22%', '--theme-mix-elevated': dark ? '46%' : '28%', '--theme-mix-bubble': dark ? '46%' : '0%'
})
const lum = (hex) => { const m = /^#?([0-9a-f]{6})/i.exec(hex); if (!m) return null; const n = parseInt(m[1], 16); return (0.2126 * (n >> 16) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255)) / 255 }
let looks = []
for (const [name, t] of Object.entries(BUILTIN_THEMES)) for (const mode of ['light', 'dark']) {
  const colors = mode === 'dark' ? t.darkColors ?? t.colors : t.colors
  const l = lum(colors.background), dark = l === null ? mode === 'dark' : l <= 0.5
  for (const shell of name === 'portal' ? ['portal'] : ['portal', 'classic']) {
    const key = `${name}-${dark ? 'dark' : 'light'}-${shell}`
    if (!looks.some((x) => x.key === key)) looks.push({ key, name, dark, shell, vars: vars(colors, dark) })
  }
}
if (process.env.DROPDOWN_QUICK) looks = looks.filter((l) => /^(portal-dark-portal|nous-light-classic|mono-dark-portal)$/.test(l.key))
const receipt = { pluginSha256: createHash('sha256').update(await readFile(pluginPath)).digest('hex'), cssFiles, looks: looks.map((l) => l.key), results: [], selects: {}, errors: [], harnessFailures: [] }
const browser = await chromium.launch({ executablePath: process.env.NOTES_CHROME, headless: true })
receipt.browser = browser.version()
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, timezoneId: 'America/New_York', locale: 'en-US' })
ctx.setDefaultTimeout(4000)
await ctx.route('**/*', (r) => new URL(r.request().url()).origin === origin ? r.continue() : r.abort())
const page = await ctx.newPage(), lab = await ctx.newPage()
page.on('pageerror', (e) => receipt.errors.push(String(e)))
await page.clock.setFixedTime(new Date(NOW))
await page.bringToFront()
const row = (t) => page.locator('.hn-scroll .hn-row').filter({ hasText: t }).first()
const folder = (t) => page.locator('.hn-folder').filter({ hasText: t }).first()
const btn = (name) => page.locator('.hn-ed-toolbar').getByRole('button', { name, exact: true })
const openNote = async () => { await row('Alpha revised today').click(); await page.locator('.hn-editor').getByText('Line 3 MMMM').waitFor() }
const fromMore = (item, tb) => async () => { await openNote(); await page.waitForTimeout(250); const b = page.locator(`.hn-ed-toolbar [data-tb=${tb}]`); if (await b.count()) await b.click(); else { await btn('More').click(); await page.locator('.hn-more').getByRole('button', { name: item, exact: true }).click() } }
const cases = {
  'note right-click': ['.hn-cmenu', async () => { if (page.viewportSize().width > 680) await openNote(); await row('Alpha revised today').click({ button: 'right' }) }],
  'folder right-click': ['.hn-cmenu', async () => { await openNote(); await folder('Folder number 3').click({ button: 'right' }) }, 'wide'],
  'report right-click': ['.hn-cmenu', async () => { await openNote(); await row('Kept synthetic report').click({ button: 'right' }) }, 'wide'],
  'deleted note right-click': ['.hn-cmenu', async () => { await folder('Recently Deleted').click(); await row('Deleted pinned note').click({ button: 'right' }) }, 'wide'],
  'Format (Aa)': ['.hn-popover', fromMore('Paragraph Style…', 'format')],
  'Share / Export': ['.hn-popover', fromMore('Share / Export…', 'share')],
  'Record': ['.hn-recmenu', async () => { await openNote(); await btn('Record').click() }],
  'More': ['.hn-more', async () => { await openNote(); await btn('More').click() }],
  'Note Info': ['.hn-info', async () => { await openNote(); await btn('More').click(); await page.locator('.hn-more').getByRole('button', { name: 'Note Info…' }).click() }],
  'Find in note': ['.hn-find', async () => { await openNote(); await btn('More').click(); await page.locator('.hn-more').getByRole('button', { name: 'Find in Note…' }).click(); await page.getByLabel('Find in note', { exact: true }).fill('dense') }],
  'selection bar': ['.hn-float', async () => { await openNote(); await page.locator('.hn-editor').getByText('Line 6 MMMM').selectText(); await page.locator('.hn-editor').press('Shift+ArrowLeft') }],
  'Smart folder dialog': ['.hn-modal', async () => { await openNote(); await folder('Demo notes').dblclick() }, 'wide'],
  'Lock dialog': ['.hn-modal', fromMore('Lock Note', 'lock')],
  'Ask AI': ['.hn-modal', async () => { await openNote(); await btn('Ask AI').click() }]
}
const compare = (a, b) => lab.evaluate(async ([a, b]) => {
  const px = async (s) => { const i = new Image(); i.src = 'data:image/png;base64,' + s; await i.decode(); const c = new OffscreenCanvas(i.width, i.height), g = c.getContext('2d'); g.drawImage(i, 0, 0); return g.getImageData(0, 0, i.width, i.height).data }
  const [x, y] = [await px(a), await px(b)]; let max = 0, changed = 0; const n = x.length / 4, hist = new Map()
  for (let i = 0; i < x.length; i += 4) { const d = Math.max(Math.abs(x[i] - y[i]), Math.abs(x[i + 1] - y[i + 1]), Math.abs(x[i + 2] - y[i + 2])); if (d > max) max = d; if (d > 3) changed++; const k = `${x[i]},${x[i + 1]},${x[i + 2]}`; hist.set(k, (hist.get(k) || 0) + 1) }
  return { max, changedPct: +(100 * changed / n).toFixed(1), surface: [...hist].sort((p, q) => q[1] - p[1])[0][0].split(',').map(Number) }
}, [a.toString('base64'), b.toString('base64')])
const inspect = (sel, surface) => page.evaluate(([sel, surface]) => {
  const el = document.querySelector(sel), r = el.getBoundingClientRect(), covered = []
  for (let i = 1; i < 10; i++) for (let j = 1; j < 10; j++) { const x = r.left + r.width * i / 10, y = r.top + r.height * j / 10, h = document.elementFromPoint(x, y); if (!h || !el.contains(h)) covered.push([Math.round(x), Math.round(y), h?.className || String(h)]) }
  const c = new OffscreenCanvas(1, 1).getContext('2d', { willReadFrequently: true })
  const paint = (over, base) => { c.fillStyle = `rgb(${base})`; c.fillRect(0, 0, 1, 1); c.fillStyle = over; c.fillRect(0, 0, 1, 1); return [...c.getImageData(0, 0, 1, 1).data].slice(0, 3) }
  const L = (p) => { const [a, b, d] = p.map((v) => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4 }); return .2126 * a + .7152 * b + .0722 * d }
  const texts = []
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
  while (w.nextNode()) { const t = w.currentNode, p = t.parentElement; if (!t.data.trim() || p.closest(':disabled,option,textarea')) continue
    const chain = []; for (let e = p; e !== el; e = e.parentElement) chain.unshift(e)
    let bg = surface; for (const e of chain) bg = paint(getComputedStyle(e).backgroundColor, bg)
    const fg = paint(getComputedStyle(p).color, bg), [a, b] = [L(fg), L(bg)].sort((m, n) => n - m)
    texts.push({ text: t.data.trim().slice(0, 40), ratio: +((a + .05) / (b + .05)).toFixed(2) }) }
  texts.sort((a, b) => a.ratio - b.ratio)
  return { rect: [r.left, r.top, r.width, r.height].map(Math.round), offscreen: r.left < 0 || r.top < 0 || r.right > innerWidth + .5 || r.bottom > innerHeight + .5, covered: covered.length, coveredBy: covered[0], lowest: texts.slice(0, 3), texts: texts.length, itemsOverflowX: el.scrollWidth > el.clientWidth + 1 }
}, [sel, surface])
const applyLook = (look) => page.evaluate((l) => {
  const r = document.documentElement
  for (const [k, v] of Object.entries(l.vars)) r.style.setProperty(k, v)
  r.style.setProperty('color-scheme', l.dark ? 'dark' : 'light'); r.classList.toggle('dark', l.dark)
  r.dataset.hermesTheme = l.name; r.dataset.hermesMode = l.dark ? 'dark' : 'light'
  if (l.shell === 'portal') r.dataset.shell = 'portal'; else delete r.dataset.shell
  if (l.name !== 'portal') r.dataset.customSkin = ''; else delete r.dataset.customSkin
}, look)
const HOT = '#app,.hn-root,.hn-col,.hn-scroll,.hn-row,.hn-folder,.hn-toolbar,.hn-editor,.hn-editor *{background:#ff00ff !important;color:#00ff00 !important}.hn-modal-bg{background:#ff00ff !important}'
const boot = async (look) => { await page.goto(origin); await page.evaluate(() => localStorage.clear()); await page.reload(); await applyLook(look); await row('Alpha revised today').waitFor() }
const run = async (look, size, name) => {
  const [sel, open] = cases[name], id = `${look.key} ${size.join('x')} ${name}`
  try {
    await page.setViewportSize({ width: size[0], height: size[1] })
    await boot(look); await open()
    const m = page.locator(sel).first(); await m.waitFor()
    await page.mouse.move(size[0] - 2, size[1] - 2); await page.waitForTimeout(220)
    const box = await m.boundingBox(), clip = { x: Math.max(0, box.x + 7), y: Math.max(0, box.y + 7), width: Math.min(box.width - 14, size[0] - box.x - 8), height: Math.min(box.height - 14, size[1] - box.y - 8) }
    if (process.env.DROPDOWN_QUICK || look.key.startsWith('portal')) await page.screenshot({ path: path.join(out, id.replace(/[^\w.-]+/g, '_') + '.png') })
    const a = await page.screenshot({ clip }), tag = await page.addStyleTag({ content: HOT }); await page.waitForTimeout(60)
    const b = await page.screenshot({ clip }); await tag.evaluate((e) => e.remove())
    const bleed = await compare(a, b), info = await inspect(sel, bleed.surface)
    const bad = []
    if (bleed.changedPct > 0.5) bad.push('see-through')
    if (info.offscreen) bad.push('off-screen')
    if (info.covered) bad.push('covered')
    if (info.lowest[0]?.ratio < 3) bad.push('low-contrast')
    receipt.results.push({ look: look.key, size: size.join('x'), name, bad, bleed, ...info })
  } catch (e) { receipt.harnessFailures.push({ id, error: String(e).split('\n').slice(0, 3).join(' | ') }) }
}
try {
  for (const look of looks) for (const name of Object.keys(cases)) await run(look, [1440, 900], name)
  for (const look of looks.filter((l) => /^(portal-dark|portal-light)/.test(l.key))) for (const size of [[820, 640], [600, 520]]) for (const name of Object.keys(cases).filter((n) => !cases[n][2])) await run(look, size, name)
  // Native <select> lists: the browser paints them outside the page, so check the colours it is handed.
  for (const look of looks) {
    await page.setViewportSize({ width: 1440, height: 900 }); await boot(look); await openNote()
    receipt.selects[look.key] = await page.evaluate(() => {
      const c = new OffscreenCanvas(1, 1).getContext('2d'), rgba = (v) => { c.clearRect(0, 0, 1, 1); c.fillStyle = v; c.fillRect(0, 0, 1, 1); return [...c.getImageData(0, 0, 1, 1).data] }
      return [...document.querySelectorAll('select')].map((s) => { const o = getComputedStyle(s.options[0]), r = s.getBoundingClientRect(); return { label: s.getAttribute('aria-label') || s.title, bg: rgba(o.backgroundColor), fg: rgba(o.color), visible: s.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)), clipped: s.scrollWidth > s.clientWidth + 1 } })
    })
  }
} finally { await browser.close(); server.close(); await writeFile(path.join(out, 'results.json'), JSON.stringify(receipt, null, 1)) }
const by = {}
for (const r of receipt.results) { const k = (by[r.name] ??= { runs: 0, bad: {}, worstBleed: 0, lowest: 99 }); k.runs++; for (const b of r.bad) k.bad[b] = (k.bad[b] || 0) + 1; k.worstBleed = Math.max(k.worstBleed, r.bleed.changedPct); if (r.lowest[0] && r.lowest[0].ratio < k.lowest) { k.lowest = r.lowest[0].ratio; k.lowestAt = `${r.look}: ${r.lowest[0].text}` } }
console.log(receipt.pluginSha256, receipt.browser, `${looks.length} looks`)
console.table(Object.fromEntries(Object.entries(by).map(([k, v]) => [k, { runs: v.runs, bad: JSON.stringify(v.bad), worstBleedPct: v.worstBleed, lowest: v.lowest, at: v.lowestAt }])))
const sels = Object.entries(receipt.selects).flatMap(([look, a]) => a.map((s) => ({ look, ...s })))
console.log('selects', sels.length, 'translucent list bg:', sels.filter((s) => s.bg[3] < 255).length, 'hidden:', sels.filter((s) => !s.visible).length, 'example', JSON.stringify(sels[0]))
console.log('page errors', receipt.errors.length, receipt.errors.slice(0, 3), 'harness failures', receipt.harnessFailures.length, receipt.harnessFailures.slice(0, 6))
process.exitCode = receipt.results.some((r) => r.bad.length) || sels.some((s) => s.bg[3] < 255 || !s.visible) || receipt.errors.length || receipt.harnessFailures.length ? 1 : 0
