// Before/after screenshots of every non-home page, from the built dist/.
// Usage: node scripts/capture-pages.mjs before|after
import {chromium} from 'playwright'
import {createServer} from 'node:http'
import {readFile,stat,mkdir} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const label=process.argv[2]||'after'
const root=fileURLToPath(new URL('../',import.meta.url)),out=path.join(root,'notes/vibe-pages')
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.jpg':'image/jpeg','.webp':'image/webp','.avif':'image/avif','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm'}
const server=createServer(async(req,res)=>{try{const base=path.join(root,'dist');let file=path.resolve(base,'.'+decodeURIComponent(new URL(req.url,'http://l').pathname));if((await stat(file)).isDirectory())file=path.join(file,'index.html');res.writeHead(200,{'Content-Type':types[path.extname(file)]||'application/octet-stream'});res.end(await readFile(file))}catch{res.writeHead(404);res.end()}})
await new Promise(r=>server.listen(0,'127.0.0.1',r))
const origin=`http://127.0.0.1:${server.address().port}`
await mkdir(out,{recursive:true})
const pages=[['download','/download/'],['faq','/faq/'],['guide','/guide/'],['guide-lesson','/guide/memory/'],['releases','/releases/'],['contact','/contact/'],['account','/account/'],['beta','/beta/'],['privacy','/privacy/'],['terms','/terms/'],['policy-privacy-v1','/privacy/v1/'],['404','/404/']]
const browser=await chromium.launch()
for(const [kind,vp] of [['desktop',{width:1440,height:900}],['phone',{width:390,height:844}]]){
 const page=await browser.newPage({viewport:vp,reducedMotion:'reduce',deviceScaleFactor:1})
 for(const [name,url] of pages){
  await page.goto(origin+url,{waitUntil:'networkidle'})
  const h=await page.evaluate(()=>document.documentElement.scrollHeight)
  for(let y=0;y<h;y+=vp.height/2){await page.evaluate(v=>scrollTo(0,v),y);await page.waitForTimeout(60)}
  await page.evaluate(()=>scrollTo(0,0));await page.waitForTimeout(300)
  await page.screenshot({path:path.join(out,`${label}-${name}-${kind}.png`),fullPage:true})
  console.log(kind,name,await page.evaluate(()=>({sw:document.documentElement.scrollWidth,iw:innerWidth})))
 }
 await page.close()
}
await browser.close();server.close()
