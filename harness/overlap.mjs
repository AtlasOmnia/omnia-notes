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
const src=(await readFile('harness/browser-entry.mjs','utf8')).replace('storage, rest: world.rest',`storage, os:{writeClipboard: async t=>{world.synthetic=t;return true}},rest:async(p,o)=>{
 if(o?.method==='DELETE'){const n=world.data.notes.find(n=>p==='/notes/'+n.id);window.events.push([window.prof,p]); await new Promise(r=>window.pending.push(r));n.deleted_at=Date.now()/1000;return {ok:true}}
 if(o?.method==='PUT'&&o.body.html){const n=world.data.notes.find(n=>p==='/notes/'+n.id);world.writes.push([p,o.body]);n.rev++;n.html=o.body.html;return structuredClone(n)}return world.rest(p,o)
}`)
const app=src.replace('window.H.remount()',`window.prof='default'; window.ls=new Set();window.pending=[];window.events=[];window.switchTo=p=>{window.prof=p;void qc.invalidateQueries();for(const f of [...window.ls]) f(p)};window.H.remount()`)
const js=(await esbuild.build({stdin:{contents:app,resolveDir:path.resolve('harness')},bundle:true,write:false,format:'iife',platform:'browser',nodePaths:[deps],define:{'process.env.NODE_ENV':'"production"'},plugins:[{name:'sdk',setup(b){b.onResolve({filter:/^@hermes\/plugin-sdk$/},()=>({path:path.resolve('harness/overlap-sdk.mjs')}))}}]})).outputFiles[0].text
const html=await readFile('harness/index.html','utf8')
const browser=await chromium.launch({executablePath:process.env.NOTES_CHROME,headless:true,args:['--disable-background-networking']});try{
const ctx=await browser.newContext({viewport:{width:375,height:850},offline:true});await ctx.route('**/*',r=>r.request().url()==='http://offline.invalid/'?r.fulfill({body:html,contentType:'text/html'}):r.request().url()==='http://offline.invalid/bundle.js'?r.fulfill({body:js,contentType:'text/javascript'}):r.abort());
for (const first of [0,1]) {
  const page=await ctx.newPage()
  page.setDefaultTimeout(4000)
  const e=page.locator('.hn-editor')
  const btn=name=>page.getByRole('button',{name,exact:true})
  await page.setViewportSize({width:1024,height:850})
  await page.goto('http://offline.invalid/')
  await page.locator('[data-note-id=a]').click()
  await expect(e).toContainText('Editor content')
const turn=async name=>{await page.evaluate(p=>window.switchTo(p),name);await expect(e).toContainText('Editor content');await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))))}
const begin=async id=>{await btn('Select').click();await page.locator('[data-note-id='+id+']').click();await btn('Move selected notes to Recently Deleted').click();await btn('Move to Recently Deleted').click()}
  const focusable=()=>e.evaluate(x=>{x.focus();return document.activeElement===x})
  const check=async locked=>{
    assert.equal(await page.locator('.hn-detail').evaluate(x=>x.inert),locked)
    assert.equal(await focusable(),!locked)
  }
  await turn('worker');await turn('default');await begin('b');await check(true)
  await turn('worker');await begin('c');await check(true)
  assert.deepEqual(await page.evaluate(()=>window.events),[['default','/notes/b'],['worker','/notes/c']])
  for (const i of [first,1-first]) {
    await page.evaluate(index=>window.pending[index](),i)
    await expect(page.locator(`[data-note-id=${i?'c':'b'}]`)).toHaveCount(0)
    await check(i===first)
  }
  await page.locator('[data-note-id=p1]').click()
  await expect(e).toContainText('Pinned older');await check(false)
  await page.keyboard.insertText('Typing restored')
  await expect(e).toContainText('Typing restored')
  console.log('PASS profile overlap, first completion',first,'focus and typing restored')
  await page.close()
}
} finally {await browser.close()}
