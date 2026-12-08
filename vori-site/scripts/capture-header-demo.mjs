// Screenshots of the transparent-header hero demo, from the built dist/.
import {chromium} from 'playwright'
import {createServer} from 'node:http'
import {readFile,stat,mkdir} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const root=fileURLToPath(new URL('../',import.meta.url)),out=path.join(root,'notes/hero-demo/header')
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.jpg':'image/jpeg','.webp':'image/webp','.avif':'image/avif','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm'}
const server=createServer(async(req,res)=>{try{const base=path.join(root,'dist');let file=path.resolve(base,'.'+decodeURIComponent(new URL(req.url,'http://l').pathname));if((await stat(file)).isDirectory())file=path.join(file,'index.html');res.writeHead(200,{'Content-Type':types[path.extname(file)]||'application/octet-stream'});res.end(await readFile(file))}catch{res.writeHead(404);res.end()}})
await new Promise(r=>server.listen(0,'127.0.0.1',r))
const origin=`http://127.0.0.1:${server.address().port}`
await mkdir(out,{recursive:true})
const names=['garden','sea','kitchen','desk'],browser=await chromium.launch()
for(const [kind,vp] of [['desktop',{width:1440,height:900}],['phone',{width:390,height:844}]]){
 const page=await browser.newPage({viewport:vp,reducedMotion:'reduce'})
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 for(let i=0;i<4;i++){
  await page.locator('[data-dot]').nth(i).click();await page.mouse.move(vp.width/2,vp.height-5)
  await page.waitForTimeout(900)
  await page.screenshot({path:path.join(out,`${kind}-${i+1}-${names[i]}.png`)})
 }
 if(kind==='desktop'){await page.evaluate(()=>scrollTo(0,innerHeight+200));await page.waitForTimeout(500);await page.screenshot({path:path.join(out,'desktop-below-hero.png')})}
 console.log(kind,await page.evaluate(()=>({over:document.querySelector('[data-site-header]').hasAttribute('data-over-hero'),sw:document.documentElement.scrollWidth,iw:innerWidth})))
 await page.close()
}
await browser.close();server.close()
