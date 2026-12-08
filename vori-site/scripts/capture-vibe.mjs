// Full-page and per-section screenshots of the home page, from the built dist/.
// Usage: node scripts/capture-vibe.mjs before|after
import {chromium} from 'playwright'
import {createServer} from 'node:http'
import {readFile,stat,mkdir} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const label=process.argv[2]||'after'
const root=fileURLToPath(new URL('../',import.meta.url)),out=path.join(root,'notes/vibe')
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.jpg':'image/jpeg','.webp':'image/webp','.avif':'image/avif','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm'}
const server=createServer(async(req,res)=>{try{const base=path.join(root,'dist');let file=path.resolve(base,'.'+decodeURIComponent(new URL(req.url,'http://l').pathname));if((await stat(file)).isDirectory())file=path.join(file,'index.html');res.writeHead(200,{'Content-Type':types[path.extname(file)]||'application/octet-stream'});res.end(await readFile(file))}catch{res.writeHead(404);res.end()}})
await new Promise(r=>server.listen(0,'127.0.0.1',r))
const origin=`http://127.0.0.1:${server.address().port}`
await mkdir(out,{recursive:true})
const sections=[['orbit','.work-in-orbit'],['showcase','.benefits-wrap'],['local','.local-story'],['closing','.closing']]
const browser=await chromium.launch()
for(const [kind,vp] of [['desktop',{width:1440,height:900}],['phone',{width:390,height:844}]]){
 const page=await browser.newPage({viewport:vp,reducedMotion:'reduce',deviceScaleFactor:kind==='phone'?2:1})
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 // Walk the page so every lazy image and arrival has fired, then return to the top.
 const h=await page.evaluate(()=>document.documentElement.scrollHeight)
 for(let y=0;y<h;y+=vp.height/2){await page.evaluate(v=>scrollTo(0,v),y);await page.waitForTimeout(120)}
 await page.evaluate(()=>scrollTo(0,0));await page.waitForTimeout(600)
 await page.screenshot({path:path.join(out,`${label}-${kind}.png`),fullPage:true})
 await page.addStyleTag({content:'.site-header,[data-section-stepper],.section-stepper{visibility:hidden}'})
 for(const [name,sel] of sections){const el=page.locator(sel).first();await el.scrollIntoViewIfNeeded();await page.waitForTimeout(300);await el.screenshot({path:path.join(out,`${label}-${kind}-${name}.png`)})}
 console.log(kind,await page.evaluate(()=>({sw:document.documentElement.scrollWidth,iw:innerWidth})))
 await page.close()
}
await browser.close();server.close()
