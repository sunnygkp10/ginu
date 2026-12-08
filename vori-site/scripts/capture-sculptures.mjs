// Capture only the local renderer's pixels. Labels and the logo remain real HTML.
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {readFile,stat,writeFile} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
import {chromium} from 'playwright'
const root=fileURLToPath(new URL('../',import.meta.url))
const types={'.html':'text/html','.css':'text/css','.js':'text/javascript','.png':'image/png','.woff2':'font/woff2'}
const server=createServer(async(req,res)=>{try{let file=path.join(root,'dist',new URL(req.url,'http://local').pathname);if((await stat(file)).isDirectory())file=path.join(file,'index.html');res.writeHead(200,{'Content-Type':types[path.extname(file)]||'text/plain'});res.end(await readFile(file))}catch{res.writeHead(404);res.end()}})
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
const browser=await chromium.launch({headless:true}),frames=[]
try {
 const page=await browser.newPage({viewport:{width:1440,height:1000},reducedMotion:'reduce'})
 // Preserve the buffer only in this asset capture session; normal rendering
 // keeps the default low-cost context and uses compositor-based verification.
 await page.addInitScript(()=>{const original=HTMLCanvasElement.prototype.getContext;HTMLCanvasElement.prototype.getContext=function(type,options){return original.call(this,type,type==='webgl'?{...options,preserveDrawingBuffer:true}:options)}})
 await page.goto(`http://127.0.0.1:${server.address().port}`,{waitUntil:'networkidle'})
 await page.locator('.sculpture').scrollIntoViewIfNeeded()
 for(let i=0;i<6;i++) {
  await page.getByRole('tab').nth(i).click()
  await page.waitForFunction(index=>document.querySelector('[data-sculpture]').dataset.form===String(index),i)
  const data=await page.locator('canvas').evaluate(el=>el.toDataURL('image/png'))
  const bytes=Buffer.from(data.split(',')[1],'base64')
  assert.ok(bytes.length>10000,'The renderer must produce a real image')
  frames.push(bytes)
 }
} finally {await browser.close();await new Promise(resolve=>server.close(resolve))}
for(const [i,bytes] of frames.entries())await writeFile(path.join(root,`src/assets/sculptures/form-${i}.png`),bytes)
console.log(`Captured ${frames.length} labelled-in-HTML sculpture fallbacks`)
