// Render the actual plugin with the SDK boundary and fictional data only.
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'
import { createRequire } from 'node:module'
import assert from 'node:assert/strict'
const deps = resolve(process.env.NOTES_TEST_DEPS || 'harness/node_modules')
const load = createRequire(import.meta.url)
const { build } = load(resolve(deps, 'esbuild'))
const { chromium, expect } = load(resolve(deps, '@playwright/test'))
const source = await readFile('harness/browser-entry.mjs','utf8')
const setup = `
world.data.report_refs=[]
const examples=[['Weekend plans','Reserve two campsites near the trailhead.'],['Books to read','Collect recommendations from the book club.'],['Studio ideas','Make room for sketches, plants and a reading chair.'],['Library returns','Bring the field guide back on Thursday.'],['Paint samples','Compare colors in the afternoon light.']]
world.data.notes.slice(0,5).forEach((n,i)=>{
 const [title,snippet]=examples[i];Object.assign(n,{title,snippet,html:'<h1>'+title+'</h1><div>'+snippet+'</div>'+(i===2?'<h2>Next steps</h2><ul class="hn-checklist"><li data-checked="true">Measure the room</li><li data-checked="false">Choose lighting</li><li data-checked="false">Draw a floor plan</li></ul><h2>Materials</h2><div>White oak, linen curtains and a cork board for sketches.</div>':'')})
})
const rest=world.rest
world.rest=async (path,...args)=>{const result=await rest(path,...args);if(path==='/health')result.inbox_bridge={status:'unavailable',code:'counterpart_missing'};return result}
`
const bundle=await build({stdin:{contents:source.replace('const storage =',setup+'\nconst storage ='),resolveDir:resolve('harness')},bundle:true,write:false,format:'iife',platform:'browser',nodePaths:[deps],define:{'process.env.NODE_ENV':'"production"'},plugins:[{name:'fixture',setup(b){b.onResolve({filter:/^@hermes\/plugin-sdk$/},()=>({path:resolve('harness/browser-sdk.mjs')}));b.onLoad({filter:/browser-sdk\.mjs$/},async a=>({contents:(await readFile(a.path,'utf8')).replace("className: 'codicon'","className: 'codicon codicon-'+name")}))}}]})
const codicons=deps+'/@vscode/codicons/dist/codicon'
const icons=await readFile(codicons+'.css','utf8')
const font=await readFile(codicons+'.ttf')
const html=(await readFile('harness/index.html','utf8')).replace('<style>',()=>'<style>'+icons.replace(/url\([^)]+\)/g,()=>`url(data:font/ttf;base64,${font.toString('base64')})`)).replace('<script type="module" src="/bundle.js"></script>',()=>'<script>'+bundle.outputFiles[0].text.replace(/<\/script/gi,'<\\/script')+'</script>')
await mkdir('evidence',{recursive:true})
await writeFile('evidence/standalone.html',html)
const browser=await chromium.launch({executablePath:process.env.NOTES_CHROME,headless:true})
try {
 const page=await browser.newPage({viewport:{width:1280,height:780},offline:true})
 const errors=[];page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/*',route=>route.request().url()==='http://offline.invalid/'?route.fulfill({contentType:'text/html',body:html}):route.abort())
 await page.goto('http://offline.invalid/')
 await page.getByText('Studio ideas',{exact:true}).first().click()
 await expect(page.locator('.hn-editor')).toContainText('Draw a floor plan')
 await expect(page.locator('#app')).not.toContainText(/Reports|kept report|Inbox is unavailable/i)
 await page.evaluate(()=>document.fonts.ready)
 for(const theme of ['light','dark']){
   await page.evaluate(t=>document.documentElement.dataset.theme=t,theme)
   if(theme==='dark')await page.getByLabel('List view').selectOption('compact')
   await page.locator('#app').screenshot({path:`evidence/${theme}.png`})
 }
 assert.deepEqual(errors,[]);assert.equal(await page.evaluate(()=>H.world.writes.length),0)
 console.log('PASS standalone browser: no Inbox warnings, editor and compact list rendered')
} finally {await browser.close()}
