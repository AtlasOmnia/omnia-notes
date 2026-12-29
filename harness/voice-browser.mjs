// Voice lane: real-Chrome tests for the editor's Record control (Dictate, Record Audio,
// Record + Transcribe). Offline and synthetic: loopback server, every non-origin request
// aborted; the SDK boundary is harness/voice-sdk.mjs (scriptable useSurfaceDictation, chat
// recorders); getUserMedia returns an oscillator stream and MediaRecorder is a scripted fake,
// so no physical microphone, provider or network is ever touched. Backend writes land in an
// in-page synthetic store only. Writes only to a private temp dir (bundles, screenshots, receipt).
// Env: NOTES_TEST_DEPS, NOTES_CHROME, VOICE_PLUGIN (plugin.js under test; default ../desktop/plugin.js),
// VOICE_BROWSER_OUT (receipt dir), VOICE_ONLY (comma-separated test ids).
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
const { chromium, expect: baseExpect } = req('@playwright/test')
const expect = baseExpect.configure({ timeout: 2500 })
const pluginPath = path.resolve(process.env.VOICE_PLUGIN || path.join(root, 'desktop/plugin.js'))
const only = (process.env.VOICE_ONLY || '').split(',').filter(Boolean)
const out = process.env.VOICE_BROWSER_OUT || await mkdtemp(path.join(process.env.TMPDIR || os.tmpdir(), 'voice-browser-'))

// Entry: browser-entry.mjs plus an in-memory store that accepts note saves and attachment
// uploads (fixtures.mjs refuses every mutation), so autosave and audio upload are observable.
const entry = `
import React from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import plugin from ${JSON.stringify(pluginPath)}
import { createWorld } from './fixtures.mjs'
const world = createWorld(), key = 'synthetic-omnia-notes:', accepted = [], uploads = []
const copy = (v) => JSON.parse(JSON.stringify(v))
const rest = async (p, o = {}) => {
  if (!o.method || o.method === 'GET') return world.rest(p, o)
  const u = new URL(p, 'http://synthetic.local')
  const put = o.method === 'PUT' && u.pathname.match(/^\\/notes\\/([^/]+)$/)
  if (put) {
    const n = world.data.notes.find((x) => x.id === put[1])
    if (!n) throw new Error('404 synthetic note')
    const { base_rev, ...body } = o.body || {}
    Object.assign(n, body, { rev: n.rev + 1, updated_at: n.updated_at + 1 })
    accepted.push({ at: performance.now(), path: p, method: o.method, note: n.id, html: String(body.html || ''), profile: globalThis.VOICE?.profile.get() })
    return copy(n)
  }
  const up = o.method === 'POST' && u.pathname.match(/^\\/notes\\/([^/]+)\\/attachments$/)
  if (up) {
    const f = o.upload || {}, id = 'att-' + (uploads.length + 1)
    const att = { id, note_id: up[1], filename: f.filename, content_type: f.contentType, size: f.bytes?.byteLength || 0, kind: String(f.contentType || '').startsWith('audio/') ? 'audio' : 'file' }
    globalThis.H.lastAudio = f.bytes
    uploads.push({ ...att, at: performance.now(), profile: globalThis.VOICE?.profile.get(), text: f.bytes ? new TextDecoder().decode(f.bytes) : '' })
    return att
  }
  return world.rest(p, o)
}
const storage = {
  get(k, fallback) { const s = localStorage.getItem(key + k); return s === null ? fallback : JSON.parse(s) },
  set(k, v) { world.prefWrites.push([k, v]); localStorage.setItem(key + k, JSON.stringify(v)) }
}
let root, qc, route
window.H = {
  world, accepted, uploads, React, createRoot,
  unmount() { root?.unmount(); root = null; qc?.clear() },
  remount() {
    window.H.unmount()
    const regs = []
    plugin.register({ register: (r) => regs.push(r), storage, rest })
    route = regs.find((r) => r.id === 'route')
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
    root = createRoot(document.getElementById('app'))
    root.render(React.createElement(QueryClientProvider, { client: qc }, route.render()))
  }
}
window.H.remount()
`
const build = (sdk, outfile) => esbuild.build({
  stdin: { contents: entry, resolveDir: path.join(root, 'harness'), sourcefile: 'voice-entry.mjs', loader: 'js' },
  outfile: path.join(out, outfile), bundle: true, format: 'esm', platform: 'browser', nodePaths: [deps], logLevel: 'silent',
  define: { 'process.env.NODE_ENV': '"production"' },
  plugins: [{ name: 'synthetic-sdk-boundary', setup(b) { b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: path.join(root, 'harness', sdk) })) } }]
})
await build('voice-sdk.mjs', 'bundle.js')
await build('browser-sdk.mjs', 'legacy.js') // older SDK: no useSurfaceDictation export

const html = await readFile(path.join(root, 'harness/index.html'), 'utf8')
const server = http.createServer(async (request, response) => {
  const url = new URL(request.url, 'http://localhost')
  const send = (type, body) => { response.writeHead(200, { 'Content-Type': type, 'Cache-Control': 'no-store' }); response.end(body) }
  if (url.pathname === '/') return send('text/html', html)
  if (url.pathname === '/legacy') return send('text/html', html.replace('/bundle.js', '/legacy.js'))
  if (url.pathname === '/bundle.js' || url.pathname === '/legacy.js') return send('text/javascript', await readFile(path.join(out, url.pathname.slice(1))))
  response.writeHead(404); response.end()
})
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
const origin = `http://127.0.0.1:${server.address().port}`

// Synthetic media boundary, installed before any page script. getUserMedia never reaches a device.
const media = () => {
  const M = (window.MEDIA = { gum: [], recorders: [], streams: [], deny: false, delayMs: 0 })
  const gum = async (constraints) => {
    M.gum.push({ constraints: JSON.parse(JSON.stringify(constraints ?? null)), at: performance.now() })
    if (M.delayMs) await new Promise((r) => setTimeout(r, M.delayMs))
    if (M.deny) throw new DOMException('Permission denied (synthetic)', 'NotAllowedError')
    const ctx = new AudioContext(), osc = ctx.createOscillator(), dst = ctx.createMediaStreamDestination()
    osc.frequency.value = 440; osc.connect(dst); osc.start()
    M.streams.push(dst.stream)
    return dst.stream
  }
  if (!navigator.mediaDevices) Object.defineProperty(navigator, 'mediaDevices', { value: {}, configurable: true })
  Object.defineProperty(navigator.mediaDevices, 'getUserMedia', { value: gum, configurable: true, writable: true })
  Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', { value: async () => [{ kind: 'audioinput', deviceId: 'synthetic', label: 'Synthetic oscillator', groupId: 'synthetic' }], configurable: true })
  class FakeMediaRecorder extends EventTarget {
    static isTypeSupported(t) { return /^audio\/webm/.test(t) }
    constructor(stream, opts) {
      super(); this.stream = stream; this.mimeType = opts?.mimeType || 'audio/webm'; this.state = 'inactive'; this.log = []; this.n = M.recorders.length
      for (const k of ['ondataavailable', 'onstop', 'onstart', 'onpause', 'onresume', 'onerror']) this[k] = null
      M.recorders.push(this)
    }
    _fire(type, init) { const e = type === 'dataavailable' ? new BlobEvent(type, init) : new Event(type); this.dispatchEvent(e); this['on' + type]?.(e) }
    _need(ok, op) { if (!ok) throw new DOMException(`${op} in state ${this.state}`, 'InvalidStateError') }
    _data() { this._fire('dataavailable', { data: new Blob([`synthetic-audio r${this.n} #${this.log.length}`], { type: this.mimeType }) }) }
    start(slice) { this._need(this.state === 'inactive', 'start'); this.state = 'recording'; this.log.push('start'); setTimeout(() => this._fire('start')) }
    pause() { this._need(this.state !== 'inactive', 'pause'); this.state = 'paused'; this.log.push('pause'); setTimeout(() => this._fire('pause')) }
    resume() { this._need(this.state !== 'inactive', 'resume'); this.state = 'recording'; this.log.push('resume'); setTimeout(() => this._fire('resume')) }
    requestData() { this._need(this.state !== 'inactive', 'requestData'); setTimeout(() => this._data()) }
    stop() { this._need(this.state !== 'inactive', 'stop'); this.state = 'inactive'; this.log.push('stop'); setTimeout(() => { this._data(); this._fire('stop') }) }
  }
  M.native = window.MediaRecorder
  window.MediaRecorder = FakeMediaRecorder
}

const receipt = { out, plugin: pluginPath, tests: [], layout: [], screenshots: [], observations: {} }
let browser, page, errors = []
const results = { pass: 0, fail: 0 }
const t = async (id, name, fn) => {
  if (only.length && !only.includes(id)) return
  const rec = { id, name, status: 'passed' }
  errors = []
  try { await fn() ; assert.deepEqual(errors, [], 'no page errors') } catch (e) { rec.status = 'failed'; rec.failure = String(e?.message || e).split('\n').slice(0, 6).join('\n') }
  receipt.tests.push(rec)
  results[rec.status === 'passed' ? 'pass' : 'fail']++
  console.log(`${rec.status === 'passed' ? 'PASS' : 'FAIL'} ${id} ${name}${rec.failure ? '\n    ' + rec.failure.replace(/\n/g, '\n    ') : ''}`)
}

// ---- page helpers (accessible names from PLAN T1; exact text) ----
const load = async (where = '/') => {
  await page.goto(origin + where); await page.evaluate(() => localStorage.clear()); await page.reload()
  await openNote('Alpha revised today')
}
const openNote = async (title) => {
  await page.locator('.hn-row').filter({ has: page.locator('.hn-row-title', { hasText: title }) }).click()
  await expect(page.locator('.hn-editor')).toContainText(title)
}
const editor = () => page.locator('.hn-editor')
const recordButton = () => page.getByRole('button', { name: 'Record', exact: true })
const menu = () => page.getByRole('menu')
const item = (name) => menu().getByRole('menuitem', { name, exact: true })
const strip = () => page.locator('.hn-rec')
const stripButton = (name) => strip().getByRole('button', { name, exact: true })
const caretAfter = (needle, offset = needle.length) => editor().evaluate((el, [needle, offset]) => {
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n
  while ((n = w.nextNode())) { const at = n.data.indexOf(needle); if (at >= 0) { const r = document.createRange(); r.setStart(n, at + offset); r.collapse(true); el.focus(); const s = getSelection(); s.removeAllRanges(); s.addRange(r); el.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true })); el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true })); return true } }
  return false
}, [needle, offset])
const selectWord = (word) => editor().evaluate((el, word) => {
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n
  while ((n = w.nextNode())) { const at = n.data.indexOf(word); if (at >= 0) { const r = document.createRange(); r.setStart(n, at); r.setEnd(n, at + word.length); el.focus(); const s = getSelection(); s.removeAllRanges(); s.addRange(r); el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true })); return true } }
  return false
}, word)
const choose = async (name) => {
  await recordButton().click()
  await expect(menu()).toBeVisible()
  await item(name).click()
}
const V = (fn, arg) => page.evaluate(fn, arg)
const text = () => editor().innerText()
const count = (hay, needle) => hay.split(needle).length - 1
const chat = () => V(() => window.VOICE.chat)
const ops = (op) => V((op) => window.VOICE.ops(op), op)
const savedWith = (needle) => expect.poll(() => V((n) => window.H.accepted.filter((a) => a.html.includes(n)).length, needle), { timeout: 4000 }).toBeGreaterThan(0)
const tracksLive = () => V(() => window.MEDIA.streams.flatMap((s) => s.getTracks()).filter((tr) => tr.readyState !== 'ended').length)
const recorderStates = () => V(() => window.MEDIA.recorders.map((r) => ({ state: r.state, log: r.log })))
const settle = (s, opts) => V(([s, opts]) => window.VOICE.settle(s, opts), [s, opts])
const waitPending = (n = 1) => expect.poll(() => V(() => window.VOICE.pending.length)).toBe(n)
const idle = (ms) => page.waitForTimeout(ms)
const OWNER = { connectionId: 'conn-synthetic', profile: 'synthetic' }
const alpha = async (el) => { const n = await el.evaluate((c) => { const ctx = document.createElement('canvas').getContext('2d'); ctx.fillStyle = 'transparent'; ctx.fillStyle = getComputedStyle(c).backgroundColor; ctx.fillRect(0, 0, 1, 1); return ctx.getImageData(0, 0, 1, 1).data[3] }); return n }

try {
  browser = await chromium.launch({ executablePath: process.env.NOTES_CHROME, headless: true, args: ['--disable-background-networking', '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'] })
  receipt.browserVersion = browser.version()
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'en-US', timezoneId: 'America/New_York', permissions: [] })
  await context.route('**/*', (route) => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
  await context.addInitScript(media)
  page = await context.newPage()
  page.on('pageerror', (e) => errors.push(String(e)))
  page.setDefaultTimeout(4000)
  await page.clock.setFixedTime(new Date(NOW))

  await t('H0', 'Harness control (expected to pass on baseline): synthetic store autosaves, media fakes work without a device, SDK dictation stand-in round-trips', async () => {
    await load()
    await caretAfter('Editor content stays mounted.')
    await page.keyboard.type(' control-typed')
    await savedWith('control-typed')
    const m = await V(async () => {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true })
      const r = new MediaRecorder(s, { mimeType: 'audio/webm' }), got = []
      r.ondataavailable = (e) => got.push(e.data.size)
      const stopped = new Promise((done) => { r.onstop = done })
      r.start(1000); r.pause(); r.resume(); r.stop(); await stopped
      const live = s.getTracks().map((tr) => tr.readyState); s.getTracks().forEach((tr) => tr.stop())
      return { kinds: s.getTracks().map((tr) => tr.kind), live, after: s.getTracks().map((tr) => tr.readyState), got, log: r.log, label: s.getTracks()[0].label }
    })
    receipt.observations.mediaControl = m
    assert.deepEqual(m.kinds, ['audio']); assert.deepEqual(m.live, ['live']); assert.deepEqual(m.after, ['ended'])
    assert.deepEqual(m.log, ['start', 'pause', 'resume', 'stop']); assert.ok(m.got.length === 1 && m.got[0] > 0)
    assert.equal(await V(() => window.MediaRecorder.name), 'FakeMediaRecorder')
    const h = await V(async () => {
      const { React, createRoot } = window.H, V = window.VOICE, got = []
      const el = document.createElement('div'); document.body.appendChild(el)
      let api
      function Probe() { api = V.hook({ focusInput() {}, onTranscript: (x) => got.push(x), owner: { connectionId: 'conn-synthetic', profile: 'synthetic' } }); return React.createElement('i', { 'data-status': api.status, 'data-partial': api.activity.partial }) }
      const r = createRoot(el); r.render(React.createElement(Probe))
      const frame = () => new Promise((d) => setTimeout(d, 30))
      await frame(); api.dictate(); await frame(); V.partial('par'); await frame()
      const mid = [el.firstChild.dataset.status, el.firstChild.dataset.partial]
      api.dictate(); await frame(); const tx = el.firstChild.dataset.status
      V.settle('final'); await frame(); const end = el.firstChild.dataset.status
      r.unmount(); el.remove()
      return { mid, tx, end, got, start: V.ops('start').at(-1)[2], chat: V.chat.length }
    })
    receipt.observations.sdkControl = h
    assert.deepEqual(h, { mid: ['recording', 'par'], tx: 'transcribing', end: 'idle', got: ['final'], start: OWNER, chat: 0 })
    assert.equal(await V(() => window.H.uploads.length), 0)
  })

  await t('L1', 'Record button sits next to Ask AI at 1440/1024/768/375 light+dark without clipping; menu opaque, in viewport, privacy notice + exact items', async () => {
    await load()
    const toolbar = page.locator('.hn-ed-toolbar')
    for (const theme of ['light', 'dark']) {
      await page.evaluate((th) => { document.documentElement.dataset.theme = th }, theme)
      for (const width of [1440, 1024, 768, 375]) {
        await page.setViewportSize({ width, height: 800 })
        await expect.poll(() => toolbar.evaluate((tb) => Math.abs(Number(tb.dataset.measuredWidth) - (tb.clientWidth - 20))), { timeout: 1500 }).toBeLessThanOrEqual(1)
        const rec = recordButton(), ask = page.getByRole('button', { name: 'Ask AI', exact: true })
        await expect(rec).toBeVisible(); await expect(ask).toBeVisible()
        const [r, a] = [await rec.boundingBox(), await ask.boundingBox()]
        const m = await toolbar.evaluate((tb) => { const b = tb.getBoundingClientRect(); return { scroll: tb.scrollWidth, client: tb.clientWidth, clipped: [...tb.children].filter((c) => getComputedStyle(c).display !== 'none' && c.getBoundingClientRect().right > b.right + 0.5).map((c) => c.getAttribute('aria-label') || c.className), pageOverflow: document.documentElement.scrollWidth > innerWidth } })
        const gap = r.x < a.x ? a.x - (r.x + r.width) : r.x - (a.x + a.width)
        receipt.layout.push({ label: `${theme}-${width}`, record: r, ask: a, gap, ...m })
        assert.ok(Math.abs(r.y + r.height / 2 - (a.y + a.height / 2)) <= 4 && gap >= -0.5 && gap <= 12, `${theme}-${width}: Record adjacent to Ask AI (gap ${gap})`)
        assert.deepEqual(m.clipped, [], `${theme}-${width}: nothing clipped`)
        assert.ok(m.scroll <= m.client + 1 && !m.pageOverflow, `${theme}-${width}: no overflow`)
        await page.evaluate(() => document.querySelector('.hn-root').style.setProperty('--popover', 'color-mix(in srgb, var(--ui-bg-primary) 50%, transparent)'))
        await rec.click()
        await expect(menu()).toBeVisible()
        for (const name of ['Dictate', 'Record Audio', 'Record + Transcribe']) await expect(item(name)).toBeVisible()
        await expect(menu()).toContainText(/privacy|provider/i)
        const box = await menu().boundingBox()
        assert.ok(box.x >= 0 && box.x + box.width <= width + 0.5 && box.y + box.height <= 800.5, `${theme}-${width}: menu inside viewport`)
        assert.equal(await alpha(menu()), 255, `${theme}-${width}: menu opaque`)
        const file = path.join(out, `voice-menu-${theme}-${width}.png`); await page.screenshot({ path: file }); receipt.screenshots.push(file)
        await page.evaluate(() => document.querySelector('.hn-root').style.removeProperty('--popover'))
        await page.keyboard.press('Escape'); await expect(menu()).toHaveCount(0)
        await expect(page.getByRole('button', { name: 'More', exact: true })).toBeVisible()
      }
    }
    await page.evaluate(() => { document.documentElement.dataset.theme = 'light' }); await page.setViewportSize({ width: 1440, height: 900 })
  })

  await t('D1', 'Dictate: owner routed, partial shown only in strip, final inserted once at the remembered cursor, autosaved, no chat, no plugin mic', async () => {
    await load()
    const before = await editor().innerHTML()
    assert.ok(await caretAfter('Editor content', 'Editor '.length))
    await choose('Dictate')
    await expect.poll(() => ops('start').then((s) => s.length)).toBe(1)
    assert.deepEqual((await ops('start'))[0][2], OWNER, 'dictation owner is the notes connection/profile')
    await expect(strip()).toBeVisible()
    for (const b of ['Pause', 'Stop', 'Discard']) await expect(stripButton(b)).toBeVisible()
    await V(() => { window.VOICE.partial('hello wor'); window.VOICE.tick(3); window.VOICE.level.set(0.6) })
    await expect(strip()).toContainText('hello wor')
    await page.clock.setFixedTime(new Date(new Date(NOW).getTime()+3000))
    await expect(strip()).toContainText(/0:03/)
    assert.equal(await editor().innerHTML(), before, 'partial text is not written into the note')
    for (const w of [1440, 375]) { await page.setViewportSize({ width: w, height: 800 }); const f = path.join(out, `voice-strip-dictate-${w}.png`); await page.screenshot({ path: f }); receipt.screenshots.push(f) }
    await page.setViewportSize({ width: 1440, height: 900 })
    await stripButton('Stop').click()
    await waitPending()
    await settle('hello world')
    await expect(editor()).toContainText('hello world')
    const s = await text()
    assert.equal(count(s, 'hello world'), 1, 'inserted exactly once')
    assert.equal(count(s, 'hello wor'), 1, 'partial not left behind')
    assert.ok(s.indexOf('Editor') < s.indexOf('hello world') && s.indexOf('hello world') < s.indexOf('content stays'), `inserted at the cursor: ${JSON.stringify(s)}`)
    await savedWith('hello world')
    await expect(strip()).toHaveCount(0)
    assert.deepEqual(await chat(), [], 'no chat staging')
    assert.equal((await ops('stopAndSend')).length, 0, 'never stop-and-send')
    assert.equal(await V(() => window.MEDIA.gum.length), 0, 'Dictate alone opens no plugin-owned mic (SDK owns it)')
  })

  await t('D2', 'Dictate keeps a selection and edits made while recording; transcript added, not replacing', async () => {
    await load()
    assert.ok(await selectWord('stays'))
    await choose('Dictate')
    await expect(strip()).toBeVisible()
    await editor().evaluate((el) => { const d = document.createElement('div'); d.textContent = 'typed while recording'; el.appendChild(d); el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText' })) })
    await stripButton('Stop').click(); await waitPending(); await settle('spoken words')
    await expect(editor()).toContainText('spoken words')
    const s = await text()
    for (const keep of ['stays', 'typed while recording', 'Alpha revised today']) assert.ok(s.includes(keep), `kept "${keep}": ${JSON.stringify(s)}`)
    assert.equal(count(s, 'spoken words'), 1)
    await savedWith('spoken words')
    const last = await V(() => window.H.accepted.at(-1).html)
    assert.ok(last.includes('typed while recording') && last.includes('spoken words'), 'autosave carries both the edit and the transcript')
  })

  await t('D3', 'Discard drops the take: SDK cancel, no insert even if a late transcript arrives, nothing saved', async () => {
    await load()
    await caretAfter('Editor ')
    const before = await editor().innerHTML()
    await choose('Dictate'); await expect(strip()).toBeVisible()
    await V(() => window.VOICE.partial('throw me away'))
    await stripButton('Discard').click()
    await expect(strip()).toHaveCount(0)
    assert.ok((await ops('cancel')).length >= 1, 'SDK cancel called')
    // A transcription already in flight when Discard was pressed: the stale callback fires anyway.
    await V(() => { for (const i of window.VOICE.instances) i.cb.current.onTranscript('throw me away') })
    await idle(800)
    assert.equal(await editor().innerHTML(), before)
    assert.equal(await V(() => window.H.accepted.filter((a) => a.html.includes('throw me')).length), 0)
  })

  await t('D4', 'Dictate Pause/Resume finishes a segment then restarts; both segments land once, in order', async () => {
    await load()
    await caretAfter('Editor content stays mounted.')
    await choose('Dictate'); await expect(strip()).toBeVisible()
    await stripButton('Pause').click()
    await expect(stripButton('Resume')).toBeVisible()
    await expect.poll(() => ops('stop').then((s) => s.length)).toBe(1)
    await settle('first part')
    await stripButton('Resume').click()
    await expect.poll(() => ops('start').then((s) => s.length)).toBe(2)
    await expect(stripButton('Pause')).toBeVisible()
    await stripButton('Stop').click(); await waitPending(); await settle('second part')
    await expect(editor()).toContainText('second part')
    const s = await text()
    assert.equal(count(s, 'first part'), 1); assert.equal(count(s, 'second part'), 1)
    assert.ok(s.indexOf('first part') < s.indexOf('second part'), 'segments in spoken order')
    await savedWith('second part')
    assert.deepEqual(await chat(), [])
  })

  await t('R1', 'Native Chrome encoder produces decodable audio with a synthetic input alongside dictation', async () => {
    await load()
    await V(()=>{window.MediaRecorder=window.MEDIA.native})
    await choose('Record + Transcribe'); await expect(strip()).toBeVisible()
    await idle(1100)
    await stripButton('Stop').click(); await waitPending(); await settle('captured together')
    await expect.poll(()=> V(()=>window.H.uploads.length)).toBe(1)
    const duration = await V(async()=>{const ctx=new AudioContext();try{return (await ctx.decodeAudioData(new Uint8Array(window.H.lastAudio).buffer)).duration}finally{await ctx.close()}})
    assert.ok(duration > .3); receipt.observations.encodedSeconds=duration
    await savedWith('captured together')
    assert.ok(await V(()=>window.MEDIA.streams.every(s=>!s.active)))
  })
  await t('R2', 'Changing connections with the same profile cancels both streams', async () => {
    await load();await choose('Record + Transcribe'); await expect(strip()).toBeVisible()
    await V(()=>window.VOICE.focused.set({profile:'synthetic',connectionId:'different'}))
    await expect(strip()).toHaveCount(0);await idle(200)
    assert.equal(await V(()=>window.H.uploads.length),0)
    assert.ok(await V(()=>window.MEDIA.streams.every(s=>!s.active)))
    assert.ok((await ops('cancel')).length)
  })
  await t('A1', 'Record Audio: one synthetic stream, MediaRecorder pause/resume, upload as audio chip, tracks released, no STT', async () => {
    await load()
    await choose('Record Audio')
    await expect(strip()).toBeVisible()
    await expect.poll(() => V(() => window.MEDIA.recorders.length)).toBe(1)
    assert.equal(await V(() => window.MEDIA.gum.length), 1)
    assert.equal((await ops('start')).length, 0, 'audio-only does not start dictation')
    await stripButton('Pause').click(); await expect(stripButton('Resume')).toBeVisible()
    await stripButton('Resume').click(); await expect(stripButton('Pause')).toBeVisible()
    const f = path.join(out, 'voice-strip-audio-1440.png'); await page.screenshot({ path: f }); receipt.screenshots.push(f)
    await stripButton('Stop').click()
    await expect.poll(() => V(() => window.H.uploads.length), { timeout: 4000 }).toBe(1)
    const up = (await V(() => window.H.uploads))[0]
    assert.equal(up.note_id, 'a'); assert.match(up.content_type, /^audio\//)
    assert.deepEqual((await recorderStates())[0].log, ['start', 'pause', 'resume', 'stop'])
    await expect(editor().locator('.hn-audio')).toHaveCount(1)
    await savedWith('hn-audio')
    await expect.poll(tracksLive).toBe(0)
    await expect(strip()).toHaveCount(0)
  })

  await t('A2', 'Record Audio Discard: no upload, recorder stopped, tracks released', async () => {
    await load()
    await choose('Record Audio'); await expect(strip()).toBeVisible()
    await stripButton('Discard').click()
    await expect(strip()).toHaveCount(0)
    await idle(500)
    assert.equal(await V(() => window.H.uploads.length), 0)
    await expect.poll(tracksLive).toBe(0)
    assert.ok((await recorderStates()).every((r) => r.state === 'inactive'))
  })

  await t('C1', 'Record + Transcribe: recorder and dictation run together; Pause pauses audio and finishes the segment; Stop uploads audio and inserts both segments once', async () => {
    await load()
    await caretAfter('Editor content stays mounted.')
    await choose('Record + Transcribe'); await expect(strip()).toBeVisible()
    await expect.poll(() => V(() => window.MEDIA.recorders.length)).toBe(1)
    await expect.poll(() => ops('start').then((s) => s.length)).toBe(1)
    assert.deepEqual((await ops('start'))[0][2], OWNER)
    await V(() => window.VOICE.partial('segment o'))
    await expect(strip()).toContainText('segment o')
    await stripButton('Pause').click(); await expect(stripButton('Resume')).toBeVisible()
    await expect.poll(async () => (await recorderStates())[0].state).toBe('paused')
    await expect.poll(() => ops('stop').then((s) => s.length)).toBe(1)
    await settle('segment one')
    await stripButton('Resume').click()
    await expect.poll(async () => (await recorderStates())[0].state).toBe('recording')
    await expect.poll(() => ops('start').then((s) => s.length)).toBe(2)
    const f = path.join(out, 'voice-strip-combined-1440.png'); await page.screenshot({ path: f }); receipt.screenshots.push(f)
    await stripButton('Stop').click(); await waitPending(); await settle('segment two')
    await expect.poll(() => V(() => window.H.uploads.length), { timeout: 4000 }).toBe(1)
    await expect(editor()).toContainText('segment two')
    const s = await text()
    assert.equal(count(s, 'segment one'), 1); assert.equal(count(s, 'segment two'), 1)
    assert.ok(s.indexOf('segment one') < s.indexOf('segment two'))
    await expect(editor().locator('.hn-audio')).toHaveCount(1)
    await savedWith('segment two')
    await expect.poll(tracksLive).toBe(0)
    assert.deepEqual(await chat(), [])
    assert.equal(await V(() => window.MEDIA.gum.length), 1, 'plugin opens exactly one stream for the recorder')
  })

  await t('C2', 'Record + Transcribe partial failure: STT error is shown and the audio is still kept', async () => {
    await load()
    await choose('Record + Transcribe'); await expect(strip()).toBeVisible()
    await V(() => window.VOICE.partial('lost words'))
    await stripButton('Stop').click(); await waitPending()
    await V(() => window.VOICE.fail('Transcription failed (synthetic)'))
    await expect.poll(() => V(() => window.H.uploads.length), { timeout: 4000 }).toBe(1)
    await expect(editor().locator('.hn-audio')).toHaveCount(1)
    assert.ok(!(await text()).includes('lost words'), 'failed partial is not inserted as final text')
    assert.ok((await V(() => window.H.world.notices)).some((n) => n.kind === 'error'), 'an error is shown')
    await expect.poll(tracksLive).toBe(0)
  })

  await t('E1', 'Microphone denial: clear error, no strip, no recorder, no upload', async () => {
    await load()
    await V(() => { window.MEDIA.deny = true })
    await choose('Record Audio')
    await expect.poll(() => V(() => window.H.world.notices.filter((n) => n.kind === 'error' && /microphone|permission|denied/i.test(n.message)).length)).toBeGreaterThan(0)
    await expect(strip()).toHaveCount(0)
    assert.equal(await V(() => window.MEDIA.recorders.length), 0)
    assert.equal(await V(() => window.H.uploads.length), 0)
  })

  await t('E2', 'Permission race: switching notes before the mic resolves releases the stream and records nothing', async () => {
    await load()
    await V(() => { window.MEDIA.delayMs = 400 })
    await choose('Record Audio')
    await openNote('Beta created today')
    await idle(900)
    await expect.poll(() => V(() => window.MEDIA.streams.length)).toBe(1)
    await expect.poll(tracksLive).toBe(0)
    assert.ok((await recorderStates()).every((r) => r.state === 'inactive'), 'no recorder left running')
    await idle(300)
    assert.equal(await V(() => window.H.uploads.length), 0, 'no stale upload')
  })

  await t('S1', 'Late transcript after switching notes is not inserted into the other note', async () => {
    await load()
    await caretAfter('Editor ')
    await choose('Dictate'); await expect(strip()).toBeVisible()
    await stripButton('Stop').click(); await waitPending()
    await V(() => { window.deliverLate = window.VOICE.pending[0].cb.current.onTranscript })
    await openNote('Beta created today')
    await V(() => window.deliverLate('late words'))
    await idle(900)
    assert.ok(!(await text()).includes('late words'), 'not in the newly opened note')
    const hits = await V(() => window.H.accepted.filter((a) => a.html.includes('late words')).map((a) => a.note))
    assert.ok(!hits.includes('b'), `never saved into note b: ${JSON.stringify(hits)}`)
    receipt.observations.lateAfterSwitch = { savedInto: hits }
  })

  await t('S2', 'Profile switch while dictating stops the take; a late transcript writes nothing under the new profile', async () => {
    await load()
    await caretAfter('Editor ')
    await choose('Dictate'); await expect(strip()).toBeVisible()
    await V(() => window.VOICE.profile.set('other-profile'))
    await expect.poll(() => V(() => window.VOICE.ops('cancel').length + window.VOICE.ops('stop').length + window.VOICE.ops('unmount').length)).toBeGreaterThan(0)
    const pend = await V(() => window.VOICE.pending.length)
    if (pend) await settle('wrong profile words', { late: true })
    await idle(900)
    assert.equal(await V(() => window.H.accepted.filter((a) => a.html.includes('wrong profile') && a.profile === 'other-profile').length), 0)
    await expect(strip()).toHaveCount(0)
  })

  await t('U1', 'Unmount during Record + Transcribe releases tracks, stops the recorder and uploads nothing afterwards', async () => {
    await load()
    await choose('Record + Transcribe'); await expect(strip()).toBeVisible()
    await expect.poll(() => V(() => window.MEDIA.recorders.length)).toBe(1)
    await V(() => window.H.unmount())
    await idle(600)
    await expect.poll(tracksLive).toBe(0)
    assert.ok((await recorderStates()).every((r) => r.state === 'inactive'))
    assert.equal(await V(() => window.H.uploads.length), 0, 'no upload from an unmounted editor')
    if (await V(() => window.VOICE.pending.length)) await settle('after unmount', { late: true })
    await idle(300)
    assert.equal(await V(() => window.H.accepted.filter((a) => a.html.includes('after unmount')).length), 0)
  })

  await t('F1', 'Older SDK without useSurfaceDictation still loads; Record Audio works, transcription modes are unavailable', async () => {
    await load('/legacy')
    await recordButton().click(); await expect(menu()).toBeVisible()
    await expect(item('Record Audio')).toBeEnabled()
    for (const name of ['Dictate', 'Record + Transcribe']) {
      const loc = item(name)
      const n = await loc.count()
      if (n) assert.ok((await loc.isDisabled()) || (await loc.getAttribute('aria-disabled')) === 'true', `${name} unavailable without SDK dictation`)
    }
    await item('Record Audio').click(); await expect(strip()).toBeVisible()
    await stripButton('Stop').click()
    await expect.poll(() => V(() => window.H.uploads.length), { timeout: 4000 }).toBe(1)
    await expect.poll(tracksLive).toBe(0)
  })

  receipt.status = results.fail ? 'failed' : 'passed'
} catch (e) { receipt.status = 'error'; receipt.failure = String(e.stack || e); console.error(e); process.exitCode = 1 } finally {
  if (browser) await browser.close()
  await new Promise((resolve) => server.close(resolve))
  receipt.summary = results
  await writeFile(path.join(out, 'voice-browser-results.json'), JSON.stringify(receipt, null, 2) + '\n')
  await rm(path.join(out, 'bundle.js'), { force: true }); await rm(path.join(out, 'legacy.js'), { force: true })
  console.log(`voice-browser: ${results.pass} passed, ${results.fail} failed`)
  console.log(`receipt: ${path.join(out, 'voice-browser-results.json')}`)
  if (results.fail) process.exitCode = 1
}
