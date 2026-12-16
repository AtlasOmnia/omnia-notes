// Layout lane real-browser check (optional; not part of the node suite). Mirrors harness/browser.mjs:
// actual plugin route + real React/QueryClient, SDK/network boundary fixtures, loopback only, all
// other requests aborted. Bundle, screenshots and receipt go to $TMPDIR (transient), never the clone.
// Usage: NOTES_TEST_DEPS=... node harness/layout-browser.mjs
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import http from 'node:http'
import os from 'node:os'
import assert from 'node:assert/strict'
import { NOW } from './fixtures.mjs'
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const deps = process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'
const req = createRequire(deps + '/')
const esbuild = req('esbuild')
const { chromium, expect } = req('@playwright/test')
const out = path.join(process.env.TMPDIR || os.tmpdir(), 'omnia-layout-browser')
await mkdir(out, { recursive: true })
await esbuild.build({ entryPoints: [path.join(root, 'harness/browser-entry.mjs')], outfile: path.join(out, 'bundle.js'), bundle: true, format: 'esm', platform: 'browser', nodePaths: [deps], logLevel: 'error', define: { 'process.env.NODE_ENV': '"production"' }, plugins: [{ name: 'synthetic-sdk-boundary', setup(b) { b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: path.join(root, 'harness/browser-sdk.mjs') })) } }] })
const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, 'http://localhost')
  const target = url.pathname === '/' ? path.join(root, 'harness/index.html') : url.pathname === '/bundle.js' ? path.join(out, 'bundle.js') : null
  if (!target) { response.writeHead(404); response.end(); return }
  response.writeHead(200, { 'Content-Type': target.endsWith('.html') ? 'text/html' : 'text/javascript', 'Cache-Control': 'no-store' }); response.end(await readFile(target))
})
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
const origin = `http://127.0.0.1:${server.address().port}`
const receipt = { assertions: [], screenshots: [], boxes: [], errors: [], blockedRequests: [] }
const check = (name) => { receipt.assertions.push(name); console.log(`PASS ${name}`) }
let browser
try {
  browser = await chromium.launch({ executablePath: process.env.NOTES_CHROME, headless: true, args: ['--disable-background-networking'] })
  receipt.browserVersion = browser.version()
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'en-US', timezoneId: 'America/New_York' })
  await context.route('**/*', (route) => { if (new URL(route.request().url()).origin === origin) return route.continue(); receipt.blockedRequests.push(route.request().url()); return route.abort() })
  const page = await context.newPage()
  page.on('pageerror', (e) => receipt.errors.push(String(e)))
  await page.clock.setFixedTime(new Date(NOW))
  const box = (sel) => page.locator(sel).first().evaluate((el) => { const r = el.getBoundingClientRect(), s = getComputedStyle(el); return { x: Math.round(r.x), w: Math.round(r.width), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom), shown: s.display !== 'none' && r.width > 0 } })
  const cols = () => page.evaluate(() => [...document.querySelector('.hn-root').children].filter((c) => c.classList.contains('hn-col') || c.classList.contains('hn-detail')).map((c) => { const r = c.getBoundingClientRect(); return { w: Math.round(r.width), x: Math.round(r.x), shown: getComputedStyle(c).display !== 'none' && r.width > 0 } }))
  // The baseline editor toolbar (Editor lane) overflows narrow note panes; attribute overflow
  // instead of masking it: layout-owned elements must never be the cause.
  const noOverflow = async (allowEditorToolbar = false) => {
    const o = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, inner: innerWidth, grid: Math.round(document.querySelector('.hn-root').getBoundingClientRect().right), wide: [...document.querySelectorAll('.hn-root *')].filter((e) => e.getBoundingClientRect().right > innerWidth + 0.5).map((e) => ({ el: `${e.tagName}.${e.className}`, toolbar: !!e.closest('.hn-detail .hn-toolbar') })) }))
    assert.ok(o.grid <= o.inner, `root grid fits the viewport ${JSON.stringify(o)}`)
    const foreign = o.wide.filter((w) => !(allowEditorToolbar && w.toolbar))
    assert.deepEqual(foreign, [], `no horizontal overflow outside the editor toolbar ${JSON.stringify(o)}`)
    if (o.scroll > o.inner) receipt.knownBaselineOverflow = [...(receipt.knownBaselineOverflow || []), { inner: o.inner, scroll: o.scroll, source: 'editor toolbar (baseline; Editor lane)' }]
  }
  const overlap = (a, b) => a.shown && b.shown && a.x < b.right && b.x < a.right && a.top < b.bottom && b.top < a.bottom
  const row = (title) => page.locator('.hn-root > .hn-col .hn-row').filter({ has: page.locator('.hn-row-title', { hasText: title }) })
  const shot = async (name) => { await page.screenshot({ path: path.join(out, `${name}.png`) }); receipt.screenshots.push(`${name}.png`) }
  const clean = async (width) => { await page.setViewportSize({ width, height: 900 }); await page.goto(origin); await page.evaluate(() => localStorage.clear()); await page.reload(); await expect(page.locator('.hn-root')).toBeVisible() }

  // Reachability matrix with stylesheet defaults, light + dark.
  for (const theme of ['light', 'dark']) for (const width of [1440, 1024, 768, 375]) {
    await clean(width)
    await page.evaluate((t) => { document.documentElement.dataset.theme = t }, theme)
    const [side, list, detail] = await cols()
    receipt.boxes.push({ theme, width, side, list, detail })
    assert.ok(side.shown && list.shown, `folders and list reachable at ${width}`)
    await expect(page.getByRole('button', { name: 'All Notes' })).toBeVisible()
    await expect(page.locator('.hn-search').first()).toBeVisible()
    const dividers = await page.locator('[role="separator"]').evaluateAll((els) => els.map((e) => getComputedStyle(e.closest('.hn-divider')).display))
    if (width <= 680) assert.deepEqual(dividers, ['none', 'none'], 'no dividers at narrow widths')
    else {
      assert.deepEqual(dividers, ['block', 'block'])
      const sep = await box('.hn-divider-side .hn-split'); assert.ok(Math.abs(sep.x + 3 - (side.x + side.w)) <= 1, `side divider sits on the boundary at ${width}: ${JSON.stringify({ sep, side })}`)
      const hide = await box('.hn-divider-side .hn-split-btn'), newFolder = await box('.hn-foot .hn-tb')
      assert.ok(!overlap(hide, newFolder), 'Hide folders button clears the sidebar footer')
    }
    if (width === 1440 || width === 1024) assert.deepEqual([side.w, list.w], [210, 290], `baseline widths at ${width}`)
    if (width === 768) assert.deepEqual([side.w, list.w], [170, 230], 'baseline widths at 768')
    await noOverflow()
    await row('Alpha revised today').click()
    await expect(page.locator('.hn-editor')).toBeVisible()
    if (width <= 680) {
      await expect(page.getByRole('button', { name: '‹ Back' })).toBeVisible()
      await page.getByRole('button', { name: '‹ Back' }).click()
      await expect(row('Alpha revised today')).toBeVisible(); await expect(row('Alpha revised today')).toBeFocused()
    } else {
      const fb = await box('.hn-divider-list .hn-split-btn'), tb = await box('.hn-detail .hn-toolbar')
      assert.ok(!overlap(fb, tb), 'Focus on note button clears the editor toolbar')
    }
    await noOverflow(true)
    await shot(`layout-${theme}-${width}`)
  }
  check('defaults, dividers and narrow Back path at 1440/1024/768/375, light + dark; no layout-caused overflow or control overlap')

  // Real pointer drag + keyboard resize at 1440; widths survive reload.
  await clean(1440)
  const s = await box('.hn-divider-list .hn-split')
  await page.mouse.move(s.x + 4, 400); await page.mouse.down(); await page.mouse.move(s.x + 64, 400, { steps: 6 }); await page.mouse.up()
  let [side, list] = await cols()
  assert.equal(list.w, 350, 'drag widened the list by 60px')
  await page.locator('[aria-label="Resize folders"]').focus(); await page.keyboard.press('ArrowRight'); await page.keyboard.press('Shift+ArrowRight')
  ;[side, list] = await cols(); assert.equal(side.w, 290)
  await page.reload(); await expect(page.locator('.hn-root')).toBeVisible()
  ;[side, list] = await cols(); assert.deepEqual([side.w, list.w], [290, 350], 'remembered after reload')
  await page.setViewportSize({ width: 768, height: 900 })
  ;[side, list] = await cols(); const detail768 = (await cols())[2]
  assert.ok(Math.abs(side.w - 192) <= 1 && Math.abs(list.w - 268.8) <= 1, `remembered widths clamp to 25%/35% at 768: ${side.w}/${list.w}`)
  assert.ok(detail768.w >= 300, 'note pane keeps ≥40% at 768')
  await shot('layout-light-768-remembered')
  await page.setViewportSize({ width: 1440, height: 900 })
  check('real pointer drag and keyboard resize persist across reload; clamped at 768')

  // Collapse folders (button and shortcut); reachable again at 375.
  await page.getByRole('button', { name: 'Hide folders' }).click()
  ;[side, list] = await cols(); assert.ok(!side.shown); assert.equal(list.x, 0)
  const showBtn = await box('.hn-divider-side .hn-split-btn'); assert.ok(showBtn.x >= 0, 'Show folders control inside the page')
  await shot('layout-light-1440-folders-hidden')
  await page.setViewportSize({ width: 375, height: 900 })
  ;[side] = await cols(); assert.ok(side.shown, 'folders still reachable at 375 while collapsed on desktop')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.locator('.hn-search').first().focus(); await page.keyboard.press('ControlOrMeta+Backslash')
  ;[side] = await cols(); assert.ok(side.shown, 'Cmd/Ctrl+\\ shows folders again')
  check('folders collapse by button and Cmd/Ctrl+\\; collapsed pref never hides folders at 375')

  // Focus mode: double-click a row, Esc, shortcut, Exit Focus.
  await row('Alpha revised today').dblclick()
  let c = await cols(); assert.ok(!c[0].shown && !c[1].shown && c[2].w === 1440, 'focus hides both panes; note full width')
  const exit = await box('.hn-focus-exit'), tb = await box('.hn-detail .hn-toolbar')
  assert.ok(exit.shown && exit.right <= 1440 && !overlap(exit, tb), 'Exit Focus visible, clear of the toolbar')
  await expect(page.locator('.hn-focus-exit')).toBeFocused()
  await shot('layout-light-1440-focus')
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark' }); await shot('layout-dark-1440-focus'); await page.evaluate(() => { document.documentElement.dataset.theme = 'light' })
  await page.keyboard.press('Escape')
  c = await cols(); assert.ok(c[0].shown && c[1].shown)
  await expect(row('Alpha revised today')).toBeFocused()
  await page.locator('.hn-editor').click()
  await page.keyboard.press('ControlOrMeta+Shift+Backslash')
  c = await cols(); assert.ok(!c[0].shown && !c[1].shown, 'Shift+Cmd/Ctrl+\\ enters focus from the editor')
  await page.keyboard.press('ControlOrMeta+Shift+KeyF')
  await expect(page.locator('.hn-search').first()).toBeFocused()
  c = await cols(); assert.ok(c[1].shown, 'Shift+Cmd/Ctrl+F left focus mode and focused search')
  check('double-click focus, Esc return to row, shortcut focus and Shift+Cmd/Ctrl+F search in a real browser')

  const final = await page.evaluate(() => ({ writes: window.H.world.writes, immutable: JSON.stringify(window.H.world.data) === window.H.before }))
  assert.deepEqual(final.writes, []); assert.equal(final.immutable, true); assert.deepEqual(receipt.errors, []); assert.deepEqual(receipt.blockedRequests, [])
  check('no backend mutations, page errors or off-loopback requests')
  receipt.status = 'passed'
} catch (e) { receipt.status = 'failed'; receipt.failure = String(e.stack || e); console.error(e); process.exitCode = 1 }
finally {
  if (browser) await browser.close()
  await new Promise((resolve) => server.close(resolve))
  await writeFile(path.join(out, 'layout-browser-results.json'), JSON.stringify(receipt, null, 2) + '\n')
  console.log(`Browser assertions: ${receipt.assertions.length}; screenshots: ${receipt.screenshots.length}; output: ${out}`)
}
