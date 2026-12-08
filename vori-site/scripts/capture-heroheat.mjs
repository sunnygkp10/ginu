// Hero-heat proof shots: node scripts/capture-heroheat.mjs [origin]
// Screenshots at 1440 and 390, a pointer before/after pair, a short recording, and a contrast sample behind the text.
import {chromium} from 'playwright'
import {mkdir} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const origin=process.argv[2]||'http://localhost:4344'
const out=path.join(fileURLToPath(new URL('../',import.meta.url)),'out/heroheat')
await mkdir(out,{recursive:true})
const browser=await chromium.launch()
{
 const ctx=await browser.newContext({viewport:{width:1440,height:900},deviceScaleFactor:1,recordVideo:{dir:out,size:{width:1440,height:900}}})
 const page=await ctx.newPage()
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 await page.mouse.move(1400,880)
 await page.waitForTimeout(3500)
 await page.screenshot({path:path.join(out,'hero-1440.png')})
 await page.screenshot({path:path.join(out,'pointer-before-1440.png')})
 for(let i=0;i<=40;i++){await page.mouse.move(700+i*14,560+Math.sin(i/6)*40);await page.waitForTimeout(40)}
 await page.screenshot({path:path.join(out,'pointer-after-1440.png')})
 for(let i=0;i<=60;i++){await page.mouse.move(1050-i*14,520+Math.cos(i/8)*90);await page.waitForTimeout(40)}
 await page.mouse.move(1430,880);await page.waitForTimeout(2500)
 const ms=await page.evaluate(async()=>{const t=performance.now();let n=0;await new Promise(r=>{const f=()=>{n++;performance.now()-t<2000?requestAnimationFrame(f):r()};f()});return n/2})
 console.log('fps over 2s',ms)
 const names=['download','beta','how-it-works']
 for(let i=0;i<3;i++){
  const b=page.locator('.hero-btn').nth(i);await b.hover();await page.waitForTimeout(700)
  const r=await b.boundingBox()
  await page.screenshot({path:path.join(out,`button-hover-${names[i]}.png`),clip:{x:r.x-50,y:r.y-40,width:r.width+100,height:r.height+90}})
 }
 await page.mouse.move(1430,880)
 await page.keyboard.press('Tab')
 await ctx.close()
}
{
 const ctx=await browser.newContext({viewport:{width:390,height:844},hasTouch:true,isMobile:true,deviceScaleFactor:2})
 const page=await ctx.newPage()
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 await page.waitForTimeout(3000)
 await page.screenshot({path:path.join(out,'hero-390.png')})
 console.log('390 headline/download bottoms',await page.evaluate(()=>[document.querySelector('.hero-slide[data-current]').getBoundingClientRect().bottom,[...document.querySelectorAll('.hero-btn-solid')][0].getBoundingClientRect().bottom,innerHeight]))
 await ctx.close()
}
await browser.close()
