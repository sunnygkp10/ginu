// Full-page home screenshots at 390 and 1440 from the built dist/, with the product film scrolled in
// and playing. Usage: node scripts/capture-home-film.mjs <outdir>
import {chromium} from 'playwright'
import {createServer} from 'node:http'
import {readFile,stat,mkdir} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const root=fileURLToPath(new URL('../',import.meta.url)),out=path.resolve(process.argv[2]||'out/site-phone')
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.webp':'image/webp','.avif':'image/avif','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm','.mp4':'video/mp4'}
const server=createServer(async(req,res)=>{try{let f=path.resolve(root,'dist','.'+decodeURIComponent(new URL(req.url,'http://l').pathname));if((await stat(f)).isDirectory())f=path.join(f,'index.html');const b=await readFile(f);res.writeHead(200,{'content-type':types[path.extname(f)]||'application/octet-stream'});res.end(b)}catch{res.writeHead(404);res.end()}})
await new Promise(r=>server.listen(0,'127.0.0.1',r))
await mkdir(out,{recursive:true})
const browser=await chromium.launch()
for(const [w,h] of [[390,844],[1440,900]]){
 const page=await browser.newPage({viewport:{width:w,height:h}})
 await page.goto(`http://127.0.0.1:${server.address().port}/`,{waitUntil:'networkidle'})
 await page.locator('[data-product-film]').scrollIntoViewIfNeeded();await page.waitForTimeout(2500)
 console.log(w,await page.evaluate(()=>{const v=document.querySelector('[data-product-film] video');return {src:v.currentSrc.split('/').pop(),playing:!v.paused,t:v.currentTime}}))
 await page.screenshot({path:path.join(out,`home-film-${w}.png`)})
 await page.evaluate(()=>scrollTo(0,0))
 await page.screenshot({path:path.join(out,`home-${w}-full.png`),fullPage:true})
 await page.close()
}
await browser.close();server.close()
