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
 if(o?.method==='PUT'&&o.body.html){const n=world.data.notes.find(n=>p==='/notes/'+n.id);world.writes.push([p,o.body]);n.rev++;n.html=o.body.html;return structuredClone(n)}return world.rest(p,o)
}`)
const js=(await esbuild.build({stdin:{contents:src,resolveDir:path.resolve('harness')},bundle:true,write:false,format:'iife',platform:'browser',nodePaths:[deps],define:{'process.env.NODE_ENV':'"production"'},plugins:[{name:'sdk',setup(b){b.onResolve({filter:/^@hermes\/plugin-sdk$/},()=>({path:path.resolve('harness/browser-sdk.mjs')}))}}]})).outputFiles[0].text
const html=await readFile('harness/index.html','utf8')
const browser=await chromium.launch({executablePath:process.env.NOTES_CHROME,headless:true,args:['--disable-background-networking']});try{
const ctx=await browser.newContext({viewport:{width:375,height:850},offline:true});await ctx.route('**/*',r=>r.request().url()==='http://offline.invalid/'?r.fulfill({body:html,contentType:'text/html'}):r.request().url()==='http://offline.invalid/bundle.js'?r.fulfill({body:js,contentType:'text/javascript'}):r.abort());
const page=await ctx.newPage();page.setDefaultTimeout(2800);page.on('pageerror',e=>console.log('page error',e.message));const e=page.locator('.hn-editor'),alpha=page.locator('[data-note-id=a]'),beta=page.locator('[data-note-id=b]');const btn=name=>page.getByRole('button',{name,exact:true});
const open=async()=>{await page.goto('http://offline.invalid/');await alpha.click();await expect(e).toContainText('Editor content')};const outcome=async()=>page.evaluate(()=>({writes:H.world.writes.length,backup:Object.keys(localStorage).filter(k=>k.startsWith('notes-for-hermes:unsaved:')),server:H.world.data.notes.find(n=>n.id==='a').html,editor:document.querySelector('.hn-editor')?.innerHTML}))
await page.addInitScript(()=>localStorage.clear());await open();await e.click();await page.keyboard.insertText('Q-WITNESS');await expect(e).toContainText('Q-WITNESS');await page.keyboard.press('Meta+Shift+f');await expect(page.locator('.hn-search')).toBeFocused();await page.waitForTimeout(730);await alpha.click();await expect(e).toContainText('Editor content');const narrow=await outcome();
await page.setViewportSize({width:1024,height:850});await open();await e.click();await page.keyboard.insertText('Q-WITNESS');await page.keyboard.press('Meta+Shift+f');await expect(page.locator('.hn-search')).toBeFocused();await page.waitForTimeout(730);console.log('wide control',await outcome());
await open();await btn('Ask AI').click();await page.locator('.hn-ai input[type=checkbox]').check();await btn('Copy prompt').click();await page.getByLabel('Agent reply',{exact:true}).fill('R-WITNESS');await btn('Insert below').click();await expect(e).toContainText('R-WITNESS');console.log('after insert',await page.evaluate(()=>document.activeElement.className),await outcome());await beta.click();await page.waitForTimeout(730);await alpha.click();await expect(e).toContainText('Editor content');const applied=await outcome();
await open();await page.locator('.hn-search').fill('Alpha');await expect(page.locator('.hn-list-status')).toHaveCount(0);await expect(beta).toHaveCount(0);await page.locator('input[placeholder=Search]').fill('Beta');const stale=await alpha.count(); const checks={narrow:narrow.server.includes('Q-WITNESS')&&narrow.editor.includes('Q-WITNESS'),applied:applied.server.includes('R-WITNESS')&&applied.editor.includes('R-WITNESS'),fresh:stale===0};console.log(checks);assert.deepEqual(checks,{narrow:true,applied:true,fresh:true})
}finally{await browser.close()}