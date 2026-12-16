// Reports lane: kept-report annotation drafts, annotation discovery, editable copy, Sidebar
// Reports link. Actual plugin.js + real React/React Query/jsdom; only the SDK, REST, storage
// and confirm() are synthetic boundaries. No live data, no network, no installs.
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'

const req = createRequire(`${process.env.NOTES_TEST_DEPS || process.cwd() + '/harness/node_modules'}/`)
const dep = (n) => JSON.stringify(pathToFileURL(req.resolve(n)).href)
const { JSDOM } = req('jsdom')
const dom = new JSDOM('<!doctype html><html><head></head><body><div id="root"></div></body></html>', { url: 'http://synthetic.local/', pretendToBeVisual: true })
for (const key of ['window', 'document', 'navigator', 'HTMLElement', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'getComputedStyle', 'DOMParser', 'localStorage', 'sessionStorage', 'requestAnimationFrame', 'cancelAnimationFrame']) {
  Object.defineProperty(globalThis, key, { value: dom.window[key], configurable: true, writable: true })
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true
const React = req('react'), client = req('react-dom/client'), rq = req('@tanstack/react-query')

const DIGEST = 'b'.repeat(64)
const IPC = (status, detail) => new Error(`Error invoking remote method 'hermes:api': Error: ${status}: ${JSON.stringify({ detail })}`)
const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'hn-reports-lane-'))
process.on('exit', () => fs.rmSync(dir, { recursive: true, force: true }))
const sdkFile = path.join(dir, 'sdk.mjs')
fs.writeFileSync(sdkFile, `
  import { jsx } from ${dep('react/jsx-runtime')}
  import rq from ${dep('@tanstack/react-query')}
  export const useQuery = rq.useQuery, useQueryClient = rq.useQueryClient
  export const ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'nav', PALETTE_AREA = 'palette'
  const W = () => globalThis.__W
  export const host = {
    navigate: () => {}, notify: (n) => W().notices.push(n),
    state: { profile: { get: () => W().activeProfile, listen: (cb) => { globalThis.__listeners.add(cb); return () => globalThis.__listeners.delete(cb) } } }
  }
  export function Button({ children, onClick, disabled, variant, title }) { return jsx('button', { type: 'button', onClick, disabled, title, 'data-variant': variant, children }) }
  export function Codicon({ name }) { return jsx('i', { 'data-icon': name }) }
  export function GlyphSpinner() { return jsx('span', { children: '…' }) }
  export function ErrorState({ title, description }) { return jsx('div', { role: 'alert', children: [title, ' ', description] }) }
`)
const src = fs.readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
const pluginFile = path.join(dir, 'plugin.mjs')
fs.writeFileSync(pluginFile, src
  .replace("from '@hermes/plugin-sdk'", `from ${JSON.stringify(pathToFileURL(sdkFile).href)}`)
  .replace("from 'react/jsx-runtime'", `from ${dep('react/jsx-runtime')}`)
  .replace("from 'react'", `from ${dep('react')}`) + '\nexport { Sidebar as __Sidebar }\n')
let generation = 0
// A fresh module instance per test: module-level draft memory never carries between tests.
const freshPlugin = () => import(`${pathToFileURL(pluginFile).href}?t=${++generation}`)

globalThis.__listeners = new Set()
const clients = [], roots = []
globalThis.__switchProfile = (p) => {
  globalThis.__W.activeProfile = p
  for (const qc of clients) void qc.invalidateQueries()
  for (const cb of [...globalThis.__listeners]) cb(p)
}

function world(opts = {}) {
  const now = Date.now() / 1000
  const W = {
    activeProfile: 'default', calls: [], notices: [], confirms: [], confirmAnswer: true, store: new Map(),
    health: { ok: true, version: '0.2.3', features: { report_refs: 2, annotations: 1, typed_search: 1, search_filters: 1 }, inbox_bridge: { status: 'ready' } },
    folders: [{ id: 'notes', name: 'Notes', builtin: true }, { id: 'proj', name: 'Project Atlas', parent_id: null }],
    notes: [{ id: 'n1', folder_id: 'notes', title: 'Widgets plan', snippet: 'personal note', tags: [], created_at: now - 90, updated_at: now - 60, rev: 1, attachments: 0, html: '<div>Widgets plan</div>' }],
    refs: [{ id: 'r1', kind: 'inbox_report', folder_id: 'proj', ref: { inbox_profile_id: 'p1', item_id: 'i1', content_digest: DIGEST }, pinned: false, created_at: now - 30, updated_at: now - 30, deleted_at: null, rev: 1, phase: 'active', pending: null, annotation: { text: '', rev: 0 } }],
    restricted: [], profiles: {}, reportDigest: DIGEST,
    ...opts
  }
  W.ref = (id) => W.refs.find((r) => r.id === id)
  const report = () => ({
    id: 'i1', subject: 'Weekly metrics', title: 'Weekly metrics', content_digest: W.reportDigest, accepted_at: '1795386299052121000', sender: { profile_name: 'default' }, state: { is_read: true },
    attachments: [{ id: 'a1', filename: 'metrics.csv', size: 10, sha256: 'c'.repeat(64) }],
    body: '# Weekly metrics\n\n## Summary\n\nWidgets **42** — see [source](https://example.com/s) and [bad](javascript:alert(1)).\n\n<script>alert(1)</script> <img src=x onerror=alert(2)>\n\n- [x] shipped\n- [ ] follow up\n\n| metric | value |\n|---|---|\n| widgets | 42 |\n\n```\ncode <b>\n```'
  })
  W.rest = async (p0, o = {}) => {
    const profile = W.activeProfile
    const P = W.profiles[profile] || {}
    W.calls.push({ path: p0, opts: JSON.parse(JSON.stringify(o)), profile })
    if (W.hold) await W.hold
    const url = new URL(p0, 'http://x'), p = url.pathname, method = o.method || 'GET'
    let m
    if (p === '/health') return P.health || W.health
    if (p === '/state') return { folders: W.folders, notes: W.notes, smart_folders: [], lock_configured: false, report_refs: (P.refs || W.refs).map((r) => JSON.parse(JSON.stringify(r))), report_refs_restricted: P.restricted || W.restricted }
    if (p === '/report-refs/summaries') return { summaries: W.refs.filter((r) => r.phase === 'active').map((r) => ({ id: r.id, available: true, subject: 'Weekly metrics', sender_profile_name: 'default', accepted_at: '1795386299052121000' })) }
    if (p === '/attachments') return { attachments: [] }
    if (p === '/notes' && method === 'POST') {
      const note = { id: `copy${W.notes.length}`, folder_id: o.body.folder_id || 'notes', html: o.body.html || '', title: 'Weekly metrics', snippet: '', tags: [], created_at: Date.now() / 1000, updated_at: Date.now() / 1000, rev: 1, attachments: 0, pinned: false, deleted_at: null }
      W.notes.push(note)
      return { ...note }
    }
    if ((m = p.match(/^\/notes\/(\w+)$/)) && method === 'GET') { const n = W.notes.find((x) => x.id === m[1]); if (n) return { ...n } }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/report$/))) return { ref: W.ref(m[1]), report: report(), render: { format: 'markdown', trust: 'untrusted_report_body', html: false } }
    if ((m = p.match(/^\/report-refs\/(r\w+)\/annotation$/)) && method === 'PUT') {
      const r = W.ref(m[1])
      if (o.body.base_rev !== r.annotation.rev) throw IPC(409, { code: 'stale_annotation', current: r.annotation })
      r.annotation = { text: o.body.text, rev: r.annotation.rev + 1 }
      return JSON.parse(JSON.stringify(r))
    }
    throw IPC(404, `unexpected ${method} ${p0}`)
  }
  return W
}

const settle = (ms = 30) => React.act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const q = (s) => document.querySelector(s), qa = (s) => [...document.querySelectorAll(s)]
const btn = (label) => qa('button').find((b) => b.textContent.trim() === label)
const area = () => q('.hn-ann textarea')
const reportRow = () => q('.hn-row-report[data-ref-id="r1"]')
const noteRow = (title) => qa('.hn-row').find((r) => r.querySelector('.hn-row-title')?.textContent.trim() === title)
async function press(el) { assert.ok(el, 'element present'); await React.act(async () => { el.click() }); await settle() }
async function type(el, value) {
  assert.ok(el, 'field present')
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(el, value)
    el.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
  await settle()
}
async function refresh(qc) { await React.act(async () => { await qc.invalidateQueries() }); await settle(60) }
async function switchProfile(p) { await React.act(async () => { globalThis.__switchProfile(p) }); await settle(120) }
const writes = (W, re) => W.calls.filter((c) => c.opts.method && c.opts.method !== 'GET' && re.test(c.path))

async function mount(W) {
  const mod = await freshPlugin()
  globalThis.__W = W
  window.confirm = (msg) => { W.confirms.push(msg); return typeof W.confirmAnswer === 'function' ? W.confirmAnswer(msg) : W.confirmAnswer }
  localStorage.clear(); sessionStorage.clear()
  const regs = []
  mod.default.register({ register: (r) => regs.push(r), rest: W.rest, storage: { get: (k, d) => (W.store.has(k) ? W.store.get(k) : d), set: (k, v) => W.store.set(k, v) } })
  const qc = new rq.QueryClient({ defaultOptions: { queries: { retry: false, refetchInterval: false, refetchOnWindowFocus: false, gcTime: Infinity } } })
  clients.push(qc)
  document.body.innerHTML = '<div id="root"></div>'
  const root = client.createRoot(document.getElementById('root'))
  roots.push(root)
  await React.act(async () => { root.render(React.createElement(rq.QueryClientProvider, { client: qc }, regs.find((r) => r.id === 'route').render())) })
  await settle(80)
  return { mod, qc, root }
}
test.afterEach(async () => {
  while (roots.length) { const r = roots.pop(); try { await React.act(async () => r.unmount()) } catch { /* gone */ } }
  while (clients.length) clients.pop().clear()
  globalThis.__listeners.clear()
})
const setInput = (el, value) => React.act(async () => {Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(el,value); el.dispatchEvent(new window.Event('input',{bubbles:true}))})
const key = (el,key,shiftKey=false) => React.act(async () => {el.dispatchEvent(new window.KeyboardEvent('keydown',{bubbles:true,cancelable:true,key,metaKey:true,shiftKey}))})
const openN=()=>press(q('[data-note-id="n1"]'))
test('report denial after a successful read', async()=>{
 const W=world(), orig=W.rest; let denied=false
 W.rest=async(p,o)=>{if(denied && p==='/report-refs/r1/report')throw IPC(403,{code:'reader_profile_denied'});return orig(p,o)}
 const {qc}=await mount(W);await press(reportRow()); assert.ok(q('.hn-report-content')); denied=true
 await React.act(async()=>{await qc.invalidateQueries({queryKey:['hermes-notes','ref-report']})}); await settle(70)
 assert.ok(q('.hn-report-error'));assert.equal(q('.hn-report-content'),null);console.log('DENIAL',q('.hn-report-error').textContent, 'copy offered',!!btn('Make editable copy…'));assert.ok(!btn('Make editable copy…'));assert.equal(writes(W,/notes/).length,0)
})
test('lock while find is showing a body secret',async()=>{
 const W=world(),orig=W.rest, pw='synthetic-password',secret='private-witness'; let lock
 W.rest=async(p,o)=>p==='/lock'?{lock}:orig(p,o)
 const {mod,qc}=await mount(W); lock=await mod.createLock(pw,1000);const enc=await mod.encryptText(lock.key,'<h1>unrelated title</h1><div>'+secret+'</div>');Object.assign(W.notes[0],{locked:true,enc,html:''});await refresh(qc);await openN();await press(btn('Enter Password…'));await setInput(q('input[type=password]'),pw); await press(btn('Unlock'));await settle(100)
 const e=q('.hn-editor');assert.ok(e.innerHTML.includes(secret));e.focus();const r=document.createRange();r.selectNodeContents(e.lastChild); window.getSelection().removeAllRanges();window.getSelection().addRange(r);await key(e,'f');await settle(30);assert.equal(q('.hn-find input').value,secret)
 await press(q('[title="Lock All Locked Notes Now"]'));console.log('RELOCK',q('.hn-locked')?.textContent, 'editor',e.innerHTML,'find',q('.hn-find input')?.value);assert.ok(q('.hn-locked'));assert.equal(e.innerHTML,'');assert.ok(!q('.hn-find input'))
})
test('bulk confirmation through warm switch',async()=>{
 const W=world();const orig=W.rest;W.rest=async(p,o)=>{if(o?.method==='DELETE'){W.calls.push({path:p,opts:o,profile:W.activeProfile});return {ok:true}}return orig(p,o)}
 await mount(W);await switchProfile('worker');await switchProfile('default');await press(btn('Select'));await openN();await press(q('[aria-label="Move selected notes to Recently Deleted"]'));assert.ok(q('[role=alertdialog]'));await switchProfile('worker');console.log('WARM',W.activeProfile,q('[role=alertdialog]')?.textContent);assert.ok(!q('[role=alertdialog]'));assert.equal(writes(W,/notes/).length,0)
})
test('batch: switch away and back while first request pending',async()=>{
const W=world();W.notes.push({...W.notes[0],id:'n2',title:'other'});const orig=W.rest;let release;const gate=new Promise(r=>release=r);let epoch=0;const deletes=[];W.rest=async(p,o)=>{if(o?.method==='DELETE'){deletes.push([p,W.activeProfile,epoch]);await gate;return {ok:true}}return orig(p,o)}
await mount(W);await switchProfile('worker');await switchProfile('default');await press(btn('Select'));await press(q('[data-note-id=n1]'));await press(q('[data-note-id=n2]'));await press(q('[aria-label="Move selected notes to Recently Deleted"]'));await press(btn('Move to Recently Deleted'));assert.equal(deletes.length,1);epoch++;await switchProfile('worker');epoch++;await switchProfile('default');await React.act(async()=>release());await settle(70);console.log('ABA',JSON.stringify(deletes));assert.equal(deletes.length,1)
})