// Reusable isolated real-browser harness. No package installs; borrowed deps are read-only.
// --check: build, run assertions + capture matrix, close owned browser/server.
// --serve: build and serve until interrupted; prints loopback URL (synthetic fixtures only).
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import http from 'node:http'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { NOW } from './fixtures.mjs'
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const deps = process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'
const req = createRequire(deps + '/')
const esbuild = req('esbuild')
const { chromium, expect } = req('@playwright/test')
const out = path.join(root, 'harness/generated'), evidence = path.join(root, 'evidence')
await mkdir(out, { recursive: true }); await mkdir(evidence, { recursive: true })
await esbuild.build({ entryPoints: [path.join(root, 'harness/browser-entry.mjs')], outfile: path.join(out, 'bundle.js'), bundle: true, format: 'esm', platform: 'browser', nodePaths: [deps], define: { 'process.env.NODE_ENV': '"production"' }, plugins: [{ name: 'synthetic-sdk-boundary', setup(b) { b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: path.join(root, 'harness/browser-sdk.mjs') })) } }] })
const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, 'http://localhost')
  const target = url.pathname === '/' ? path.join(root, 'harness/index.html') : url.pathname === '/bundle.js' ? path.join(out, 'bundle.js') : null
  if (!target) { response.writeHead(404); response.end(); return }
  try { response.writeHead(200, { 'Content-Type': target.endsWith('.html') ? 'text/html' : 'text/javascript', 'Cache-Control': 'no-store' }); response.end(await readFile(target)) } catch { response.writeHead(500); response.end() }
})
await new Promise((resolve) => server.listen(Number(process.env.PORT || 0), '127.0.0.1', resolve))
const origin = `http://127.0.0.1:${server.address().port}`
console.log(`Synthetic Notes browser harness: ${origin}`)
if (process.argv.includes('--serve')) {
  for (const sig of ['SIGINT', 'SIGTERM']) process.once(sig, () => server.close(() => process.exit(0)))
} else {
  let browser
  const receipt = { source: 'actual staged plugin default.register route; real React + QueryClient; SDK/network boundary fixtures', pluginSha256: createHash('sha256').update(await readFile(path.join(root, 'desktop/plugin.js'))).digest('hex'), fixedTime: new Date(NOW).toISOString(), timezone: 'America/New_York', locale: 'en-US', assertions: [], screenshots: [], layout: [], errors: [] }
  const check = (name) => { receipt.assertions.push(name); console.log(`PASS ${name}`) }
  try {
    browser = await chromium.launch({ executablePath: process.env.NOTES_CHROME, headless: true, args: ['--disable-background-networking'] })
    receipt.browserVersion = browser.version()
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'en-US', timezoneId: 'America/New_York' })
    await context.route('**/*', (route) => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
    const page = await context.newPage()
    page.on('pageerror', (e) => receipt.errors.push(String(e)))
    await page.clock.setFixedTime(new Date(NOW))
    const sort = () => page.getByRole('combobox', { name: 'Sort by', exact: true })
    const rows = () => page.locator('.hn-root > .hn-col .hn-row-title')
    const expectedModified = ['Pinned older creation', 'Pinned newer creation', 'Alpha revised today', 'Kept synthetic report', 'Beta created today', 'Project only']
    const expectedCreated = ['Pinned newer creation', 'Pinned older creation', 'Beta created today', 'Kept synthetic report', 'Project only', 'Alpha revised today']
    const clean = async () => { await page.goto(origin); await page.evaluate(() => localStorage.clear()); await page.reload(); await expect(sort()).toHaveValue('modified'); await expect(rows()).toHaveText(expectedModified) }
    const capture = async (theme, width, mode) => {
      const filename = `notes-${theme}-${width}-${mode}.png`
      await page.screenshot({ path: path.join(evidence, filename) })
      receipt.screenshots.push(filename)
      const bounds = await sort().evaluate((el) => { const a = el.getBoundingClientRect(), b = el.closest('.hn-col').getBoundingClientRect(), s = getComputedStyle(el); return { select: { x: a.x, y: a.y, width: a.width, height: a.height, right: a.right }, column: { x: b.x, width: b.width, right: b.right }, font: s.font, color: s.color, background: s.backgroundColor, pageWidth: document.documentElement.scrollWidth, viewportWidth: innerWidth } })
      assert.ok(bounds.select.x >= bounds.column.x && bounds.select.right <= bounds.column.right, 'control fits list column')
      assert.ok(bounds.pageWidth <= bounds.viewportWidth, 'no page horizontal overflow')
      receipt.layout.push({ theme, width, mode, ...bounds })
    }
    for (const theme of ['light', 'dark']) {
      await page.setViewportSize({ width: 1440, height: 900 }); await clean()
      await page.evaluate((theme) => document.documentElement.dataset.theme = theme, theme)
      await capture(theme, 1440, 'modified')
      await sort().selectOption({ label: 'Date created' })
      await expect(rows()).toHaveText(expectedCreated)
      for (const width of [1440, 768, 375]) {
        await page.setViewportSize({ width, height: 900 })
        await expect(sort()).toBeVisible()
        await capture(theme, width, 'created')
      }
    }
    check('native labeled select and pinned-first order at 1440/768/375, light + dark; no overflow')
    await page.setViewportSize({ width: 1440, height: 900 })
    await expect(page.locator('.hn-root > .hn-col .hn-section')).toHaveText(['Pinned', 'Today', 'Yesterday', 'Previous 7 Days', 'October'])
    const reportRow = page.getByRole('button', { name: 'Kept report: Kept synthetic report', exact: true })
    await expect(reportRow.locator('.hn-row-meta span').first()).toHaveText('Yesterday')
    await expect(page.getByRole('button').filter({ has: page.locator('.hn-row-title', { hasText: 'Alpha revised today' }) }).locator('.hn-row-meta span').first()).toHaveText('10/22/26')
    check('selected membership timestamp controls groups and both row date kinds, not delivery date')
    await page.evaluate(() => window.H.remount())
    await expect(sort()).toHaveValue('created'); await expect(rows()).toHaveText(expectedCreated)
    await page.reload(); await expect(sort()).toHaveValue('created'); await expect(rows()).toHaveText(expectedCreated)
    check('preference survives real page unmount/remount and browser reload')
    // Attribute native-picker automation failure against an unmodified HTML select.
    // Keep keyboard acceptance explicitly unobserved when the browser cannot drive either.
    const nativeProbe = await context.newPage()
    await nativeProbe.setContent('<label>Plain<select><option value="modified">Date modified</option><option value="created" selected>Date created</option></select></label>')
    const plain = nativeProbe.locator('select')
    await plain.focus(); await plain.press('Space'); await plain.press('ArrowUp'); await plain.press('Enter')
    receipt.nativeKeyboard = { plainSelectValue: await plain.inputValue(), status: 'not_observed' }
    await nativeProbe.close(); await page.bringToFront()
    if (receipt.nativeKeyboard.plainSelectValue === 'modified') {
      await sort().focus(); await sort().press('Space'); await sort().press('ArrowUp'); await sort().press('Enter'); await expect(sort()).toHaveValue('modified'); await expect(rows()).toHaveText(expectedModified)
      await sort().press('Space'); await sort().press('ArrowDown'); await sort().press('Enter'); await expect(sort()).toHaveValue('created'); await expect(rows()).toHaveText(expectedCreated)
      receipt.nativeKeyboard.status = 'passed'
      check('native keyboard arrows + Enter switch sort with visible focus')
    } else {
      receipt.nativeKeyboard.reason = 'Headless Chrome also fails to change a plain HTML select using these keys; attended keyboard acceptance remains open.'
      console.log('LIMITATION ' + receipt.nativeKeyboard.reason)
    }
    await page.locator('.hn-row').filter({ has: page.locator('.hn-row-title', { hasText: 'Alpha revised today' }) }).click()
    const editor = page.locator('.hn-editor')
    await expect(editor).toContainText('Editor content stays mounted.')
    await editor.evaluate((el) => { window.__editorWitness = el; el.innerHTML += '<div>Unsaved DOM witness</div>' })
    await sort().selectOption('modified')
    await expect(editor).toContainText('Unsaved DOM witness')
    assert.ok(await editor.evaluate((el) => el === window.__editorWitness))
    await expect(page.locator('.hn-row.is-active .hn-row-title')).toHaveText('Alpha revised today')
    check('sort retains selected note and real editor DOM/draft witness without remount')
    await page.locator('input[placeholder="Search"]').fill('Alpha')
    await expect(rows()).toHaveText(['Alpha revised today', 'Kept synthetic report'])
    await sort().selectOption('created')
    await expect(rows()).toHaveText(['Kept synthetic report', 'Alpha revised today'])
    await expect(page.locator('input[placeholder="Search"]')).toHaveValue('Alpha')
    await page.getByLabel('Folder filter', { exact: true }).selectOption('proj')
    await expect(rows()).toHaveCount(0)
    await sort().selectOption('modified'); await expect(rows()).toHaveCount(0)
    await expect(page.getByLabel('Folder filter', { exact: true })).toHaveValue('proj')
    check('search query and server folder filters persist across sorting')
    const final = await page.evaluate(() => ({ writes: window.H.world.writes, immutable: JSON.stringify(window.H.world.data) === window.H.before, notices: window.H.world.notices }))
    assert.deepEqual(final.writes, []); assert.deepEqual(final.notices, []); assert.equal(final.immutable, true)
    assert.deepEqual(receipt.errors, [])
    check('no backend mutations or page errors')
    receipt.status = receipt.nativeKeyboard.status === 'passed' ? 'passed' : 'passed_with_limitations'
    console.log(`Browser assertions: ${receipt.assertions.length}; screenshots: ${receipt.screenshots.length}`)
  } catch (e) { receipt.status = 'failed'; receipt.failure = String(e.stack || e); console.error(e); process.exitCode = 1 }
  finally { if (browser) await browser.close(); await new Promise((resolve) => server.close(resolve)); await writeFile(path.join(evidence, 'browser-results.json'), JSON.stringify(receipt, null, 2) + '\n') }
}
