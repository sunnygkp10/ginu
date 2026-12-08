// Screenshots of the built output for the round-three visual sweep. Serves
// dist/ on a local port so nothing here depends on a dev server being up.
//
//   node scripts/capture-round3.mjs [name ...]     only the named captures
//
import {chromium} from 'playwright'
import {createServer} from 'node:http'
import {readFile,stat,mkdir} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const root=fileURLToPath(new URL('../',import.meta.url)),out=path.join(root,'review/round3')
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm','.xml':'application/xml','.txt':'text/plain'}
const server=createServer(async(req,res)=>{try{
 const relative=decodeURIComponent(new URL(req.url,'http://local').pathname),base=path.join(root,'dist')
 let file=path.resolve(base,'.'+relative)
 if((await stat(file)).isDirectory())file=path.join(file,'index.html')
 res.writeHead(200,{'Content-Type':types[path.extname(file)]||'application/octet-stream'});res.end(await readFile(file))
}catch{res.writeHead(404);res.end('Not found')}})
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
const origin=`http://127.0.0.1:${server.address().port}`
await mkdir(out,{recursive:true})
const only=process.argv.slice(2)
const wanted=name=>!only.length||only.some(prefix=>name.startsWith(prefix))
const browser=await chromium.launch()
const shots=[
 ['home','/',{full:true}],['hero','/',{}],['guide','/guide',{full:true}],['lesson','/guide/conversation',{}],['download','/download',{full:true}],['contact','/contact',{}],['footer','/',{selector:'.site-footer',scroll:'bottom'}],['privacy','/privacy',{}],['releases','/releases',{}],
]
for(const width of [1440,390]){
 const page=await browser.newPage({viewport:{width,height:width===390?844:900},deviceScaleFactor:1})
 for(const [name,route,options]of shots){
  const file=`${name}-${width}`
  if(!wanted(file))continue
  await page.goto(origin+route,{waitUntil:'networkidle'})
  if(options.full||options.scroll==='bottom'){const height=await page.evaluate(()=>document.body.scrollHeight);for(let y=0;y<height;y+=600){await page.evaluate(y=>scrollTo({top:y,behavior:'instant'}),y);await page.waitForTimeout(60)}}
  if(options.scroll==='bottom'){await page.evaluate(()=>scrollTo({top:document.body.scrollHeight,behavior:'instant'}));await page.waitForTimeout(900)}
  else{await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}));await page.waitForTimeout(900)}
  if(options.selector){await page.locator(options.selector).first().scrollIntoViewIfNeeded();await page.waitForTimeout(800);await page.locator(options.selector).first().screenshot({path:path.join(out,`${file}.png`)})}
  else await page.screenshot({path:path.join(out,`${file}.png`),fullPage:!!options.full})
  console.log(file)
 }
 await page.close()
}
await browser.close();server.close()
