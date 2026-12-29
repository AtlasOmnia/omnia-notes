// Editor lane: optional real-Chrome check of native paths jsdom cannot exercise
// (execCommand checklist Enter, CSS Highlight API, real toolbar layout widths).
// Offline: loopback server + synthetic fixtures; every non-origin request is aborted.
// Writes only to a private temp dir (bundle, screenshots, receipt); no installs.
import { readFile, writeFile, mkdtemp, rm } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import os from 'node:os'
import path from 'node:path'
import http from 'node:http'
import assert from 'node:assert/strict'
import { NOW } from './fixtures.mjs'
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const deps = process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'
const req = createRequire(deps + '/')
const esbuild = req('esbuild')
const { chromium, expect } = req('@playwright/test')
const out = process.env.EDITOR_BROWSER_OUT || await mkdtemp(path.join(process.env.TMPDIR || os.tmpdir(), 'editor-browser-'))
await esbuild.build({ entryPoints: [path.join(root, 'harness/browser-entry.mjs')], outfile: path.join(out, 'bundle.js'), bundle: true, format: 'esm', platform: 'browser', nodePaths: [deps], logLevel: 'silent', define: { 'process.env.NODE_ENV': '"production"' }, plugins: [{ name: 'synthetic-sdk-boundary', setup(b) { b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: path.join(root, 'harness/browser-sdk.mjs') })) } }] })
const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, 'http://localhost')
  const target = url.pathname === '/' ? path.join(root, 'harness/index.html') : url.pathname === '/bundle.js' ? path.join(out, 'bundle.js') : null
  if (!target) { response.writeHead(404); response.end(); return }
  response.writeHead(200, { 'Content-Type': target.endsWith('.html') ? 'text/html' : 'text/javascript', 'Cache-Control': 'no-store' }); response.end(await readFile(target))
})
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
const origin = `http://127.0.0.1:${server.address().port}`
const receipt = { out, assertions: [], observations: {}, layout: [], screenshots: [], errors: [] }
const check = (name) => { receipt.assertions.push(name); console.log(`PASS ${name}`) }
let browser
try {
  browser = await chromium.launch({ executablePath: process.env.NOTES_CHROME, headless: true, args: ['--disable-background-networking'] })
  receipt.browserVersion = browser.version()
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'en-US', timezoneId: 'America/New_York' })
  await context.route('**/*', (route) => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
  const page = await context.newPage()
  page.on('pageerror', (e) => receipt.errors.push(String(e)))
  await page.clock.setFixedTime(new Date(NOW))
  await page.goto(origin); await page.evaluate(() => localStorage.clear()); await page.reload()
  const openAlpha = async () => {
    await page.locator('.hn-row').filter({ has: page.locator('.hn-row-title', { hasText: 'Alpha revised today' }) }).click()
    await expect(page.locator('.hn-editor')).toContainText('Editor content stays mounted.')
  }
  await openAlpha()
  const toolbar = page.locator('.hn-ed-toolbar')
  const fit = async (label) => {
    // Await the resize observer's React commit, not an assumed number of frames.
    await expect.poll(() => toolbar.evaluate(tb => Math.abs(Number(tb.dataset.measuredWidth) - (tb.clientWidth - 20))), { timeout: 1200 }).toBeLessThanOrEqual(1)
    const m = await toolbar.evaluate((tb) => {
      const r = tb.getBoundingClientRect()
      const kids = [...tb.children].filter((c) => getComputedStyle(c).display !== 'none')
      return { width: Math.round(r.width), scroll: tb.scrollWidth, client: tb.clientWidth, clipped: kids.filter((c) => c.getBoundingClientRect().right > r.right + 0.5).map((c) => c.getAttribute('aria-label') || c.className), visible: [...tb.querySelectorAll('[data-tb]')].map((b) => b.getAttribute('data-tb')), pageOverflow: document.documentElement.scrollWidth > innerWidth }
    })
    receipt.layout.push({ label, ...m })
    assert.deepEqual(m.clipped, [], `${label}: no clipped toolbar controls`)
    assert.ok(m.scroll <= m.client + 1, `${label}: toolbar does not overflow`)
    assert.equal(m.pageOverflow, false, `${label}: no page horizontal overflow`)
    return m
  }
  for (const theme of ['light', 'dark']) {
    await page.evaluate((t) => { document.documentElement.dataset.theme = t }, theme)
    for (const width of [1440, 1024, 768, 375]) {
      await page.setViewportSize({ width, height: 800 })
      await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(() => done()))))))
      if (!(await toolbar.isVisible())) await openAlpha()
      const m = await fit(`${theme}-${width}`)
      await expect(page.getByRole('button', { name: 'Ask AI', exact: true })).toBeVisible()
      {
        await page.evaluate(()=>document.querySelector('.hn-root').style.setProperty('--popover','color-mix(in srgb, var(--ui-bg-primary) 50%, transparent)'))
        await page.getByRole('button', { name: 'More', exact: true }).click()
        const menu = page.locator('.hn-more')
        await expect(menu).toBeVisible()
        const box = await menu.boundingBox()
        assert.ok(box.x >= 0 && box.x + box.width <= width + 0.5, `${theme}-${width}: More menu inside viewport`)
        const file = path.join(out, `editor-${theme}-${width}-more.png`)
        await page.screenshot({ path: file }); receipt.screenshots.push(file)
        const alpha = await menu.evaluate(el=>{const ctx=document.createElement('canvas').getContext('2d');ctx.fillStyle='transparent';ctx.fillStyle=getComputedStyle(el).backgroundColor;ctx.fillRect(0,0,1,1);return ctx.getImageData(0,0,1,1).data[3]})
        assert.equal(alpha,255,`${theme}-${width} More background`)
        await page.evaluate(()=>document.querySelector('.hn-root').style.removeProperty('--popover'))
        await page.keyboard.press('Escape'); await expect(menu).toHaveCount(0)
        if (width === 375) assert.ok(m.visible.length < 18, '375: some commands moved to More')
      }
    }
  }
  check('toolbar never clips at 1440/1024/768/375 light+dark; Ask AI visible; More menu stays in viewport and Esc closes it')
  await page.evaluate(() => { document.documentElement.dataset.theme = 'light' })
  await page.setViewportSize({ width: 1440, height: 900 })
  const editor = page.locator('.hn-editor')
  // Keyboard-activated Bold keeps the remembered selection.
  await editor.evaluate((el) => {
    const t = [...el.querySelectorAll('div')].find((d) => d.textContent.includes('Editor content')).firstChild
    const r = document.createRange(); r.setStart(t, 0); r.setEnd(t, 6)
    el.focus(); const s = getSelection(); s.removeAllRanges(); s.addRange(r)
    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
  })
  await expect(page.locator('.hn-float')).toBeVisible()
  const floatBox = await page.locator('.hn-float').boundingBox(), colBox = await page.locator('.hn-detail').boundingBox()
  assert.ok(floatBox.x >= colBox.x && floatBox.x + floatBox.width <= colBox.x + colBox.width + 0.5, 'floating bar inside the editor column')
  await page.getByRole('button', { name: 'Bold (⌘B)', exact: true }).focus()
  await page.keyboard.press('Enter')
  assert.match(await editor.innerHTML(), /<b>Editor<\/b>/)
  check('floating bar appears for a real selection inside the column; keyboard Enter on Bold formats the remembered selection')
  // Native checklist Enter (Chrome execCommand path).
  await editor.evaluate((el) => {
    el.innerHTML = '<h1>Alpha revised today</h1><ul class="hn-checklist"><li data-checked="true">Done item</li><li data-checked="false">Open item</li></ul>'
    const t = el.querySelector('li').firstChild
    el.focus(); const r = document.createRange(); r.setStart(t, 9); r.collapse(true); const s = getSelection(); s.removeAllRanges(); s.addRange(r)
  })
  await page.keyboard.press('Enter')
  await page.keyboard.type('Next')
  const items = () => editor.evaluate((el) => [...el.querySelectorAll('ul.hn-checklist > li')].map((li) => [li.textContent, li.getAttribute('data-checked')]))
  assert.deepEqual(await items(), [['Done item', 'true'], ['Next', 'false'], ['Open item', 'false']])
  await page.keyboard.press('Enter'); await page.keyboard.press('Enter')
  const afterExit = await editor.evaluate((el) => ({ items: [...el.querySelectorAll('ul.hn-checklist > li')].map((li) => li.textContent), caretInList: (() => { const n = getSelection().anchorNode; const e = n?.nodeType === 3 ? n.parentElement : n; return !!e?.closest('ul.hn-checklist') })() }))
  receipt.observations.nativeChecklistExit = afterExit
  assert.deepEqual(afterExit.items, ['Done item', 'Next', 'Open item'], 'no item lost on exit')
  assert.equal(afterExit.caretInList, false, 'Enter on an empty item leaves the checklist')
  await page.keyboard.press('Meta+z')
  receipt.observations.undoAfterExit = await items()
  check('native Chrome checklist Enter continues unchecked after a checked item and exits from an empty item')
  // Find with the CSS Highlight API.
  await editor.evaluate((el) => { el.innerHTML = '<h1>Alpha revised today</h1><div>Edi<b>tor</b> content here.</div><div>Second editor line</div>'; el.focus() })
  await page.keyboard.press('Meta+Shift+f')
  assert.equal(await page.locator('.hn-find').count(), 0, 'Shift+Cmd+F not taken by the editor')
  await expect(page.locator('.hn-search')).toBeFocused()
  await editor.focus()
  await page.keyboard.press('Meta+f')
  const findInput = page.getByRole('textbox', { name: 'Find in note' })
  await expect(findInput).toBeFocused()
  await findInput.fill('editor')
  await expect(page.locator('.hn-find-count')).toHaveText('1 of 2')
  const hl = await page.evaluate(() => ({ supported: typeof Highlight === 'function', all: CSS.highlights.get('hn-find')?.size, current: CSS.highlights.get('hn-find-current')?.size }))
  receipt.observations.highlight = hl
  assert.deepEqual(hl, { supported: true, all: 2, current: 1 })
  await page.keyboard.press('Enter'); await expect(page.locator('.hn-find-count')).toHaveText('2 of 2')
  const before = await editor.innerHTML()
  await page.keyboard.press('Escape')
  await expect(page.locator('.hn-find')).toHaveCount(0)
  assert.equal(await page.evaluate(() => String(getSelection())), 'editor')
  assert.equal(await editor.innerHTML(), before)
  assert.equal(await page.evaluate(() => CSS.highlights.has('hn-find') || CSS.highlights.has('hn-find-current')), false)
  check('Cmd+F find highlights via CSS Highlight API, steps matches, Esc restores selection, note HTML unchanged')
  // Scoped size shortcut changes computed font size.
  await editor.focus()
  await page.keyboard.press('Meta+Alt+Equal')
  assert.equal(await editor.getAttribute('data-size'), 'l')
  assert.equal(await editor.evaluate((el) => getComputedStyle(el).fontSize), '16px')
  await page.keyboard.press('Meta+Alt+Digit0')
  assert.equal(await editor.getAttribute('data-size'), null)
  check('Cmd+Alt+= / Cmd+Alt+0 inside the note change and reset the real computed text size')
  const shot = path.join(out, 'editor-light-1440-find-closed.png'); await page.screenshot({ path: shot }); receipt.screenshots.push(shot)
  await page.addInitScript(() => localStorage.clear())
  await page.reload()
  await openAlpha()
  for(const theme of ['light','dark']) for(const width of [1440,768,375]) {
    await page.setViewportSize({width,height:850})
    await page.evaluate(t=>document.documentElement.dataset.theme=t,theme)
    // Desktop uses translucent fills. Neither the editor nor a tint should show through the card.
    await page.evaluate(() => document.querySelector('.hn-root').style.setProperty('--ui-bg-primary','color-mix(in srgb, currentColor 10%, transparent)'))
    await page.locator('.hn-ask').click()
    const panel=page.getByRole('dialog',{name:'Ask AI'})
    await expect(panel).toBeVisible()
    await page.screenshot({path:path.join(out,`ask-${theme}-${width}.png`)})
    assert.equal(await panel.evaluate(el=>getComputedStyle(el.parentElement).backgroundColor),'rgba(0, 0, 0, 0)')
    const alpha = await panel.evaluate(el=>{
      const ctx=document.createElement('canvas').getContext('2d');ctx.fillStyle='transparent';ctx.fillStyle=getComputedStyle(el).backgroundColor;ctx.fillRect(0,0,1,1);return ctx.getImageData(0,0,1,1).data[3]
    })
    assert.equal(alpha,255,`Ask AI panel must be opaque in ${theme} at ${width}`)
    await expect(panel.getByRole('button',{name:'Cancel'})).toBeVisible()
    await page.keyboard.press('Escape'); await expect(panel).toHaveCount(0)
  }
  await page.evaluate(()=>document.querySelector('.hn-root').style.removeProperty('--ui-bg-primary'))
  await page.setViewportSize({width:1440,height:900})
  await page.locator('.hn-ask').click()
  await expect(page.locator('.hn-ai')).toBeVisible()
  await expect(page.getByLabel('Prompt preview')).toHaveValue(/Editor content/)
  await page.keyboard.press('Escape'); await expect(page.locator('.hn-ai')).toHaveCount(0)
  check('Ask AI opens a prompt preview and cancels')
  const listView = page.getByLabel('List view')
  for (const view of ['compact','gallery','standard']) {
    await listView.selectOption(view); await expect(listView).toHaveValue(view)
    await page.screenshot({path:path.join(out,view+'.png')})
  }
  const select = page.getByRole('button',{name:'Select',exact:true})
  await select.click(); await page.locator('.hn-row[aria-pressed]').first().dblclick()
  assert.equal(await page.locator('.hn-root.is-focus').count(),0)
  await select.click()
  check('list views switch and bulk select does not trigger focus mode')
  await page.getByText('Reports',{exact:true}).first().click()
  await expect(page.locator('.hn-list-name')).toHaveText('Reports')
  await page.locator('.hn-row-report').first().click()
  const ann = page.locator('.hn-ann textarea'); await expect(ann).toBeEditable()
  await ann.fill('unsaved witness')
  await page.getByText('All Notes',{exact:true}).first().click(); await openAlpha()
  await page.locator('.hn-row-report').first().click(); await expect(ann).toHaveValue('unsaved witness')
  for(const width of [1440,768,375]) {
    await page.setViewportSize({width,height:850}); await expect(ann).toBeVisible()
    await page.screenshot({path:path.join(out,`report-${width}.png`)})
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
  }
  check('Reports opens, draft survives navigation and fits all widths')
  receipt.errors = receipt.errors.filter(Boolean)
  assert.deepEqual(receipt.errors, [])
  check('no page errors')
  receipt.status = 'passed'
} catch (e) { receipt.status = 'failed'; receipt.failure = String(e.stack || e); console.error(e); process.exitCode = 1 } finally {
  if (browser) await browser.close()
  await new Promise((resolve) => server.close(resolve))
  await writeFile(path.join(out, 'editor-browser-results.json'), JSON.stringify(receipt, null, 2) + '\n')
  await rm(path.join(out, 'bundle.js'), { force: true })
  console.log(`receipt: ${path.join(out, 'editor-browser-results.json')}`)
}
