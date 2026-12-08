// Screenshots the home film section at 1440, 1024, 768 and 390 on the site dev server (poster state, no video).
//   node scripts/capture-film-widths.mjs <outdir> <prefix>
import {chromium} from 'playwright'
import {mkdir} from 'node:fs/promises'
import path from 'node:path'
const out=path.resolve(process.argv[2]||'/tmp/siteshots3'),prefix=process.argv[3]||'after',SITE=process.env.SITE_URL||'http://localhost:4392'
await mkdir(out,{recursive:true})
const browser=await chromium.launch()
for(const [w,h] of [[1440,900],[1024,800],[768,900],[390,844]]){
 const ctx=await browser.newContext({viewport:{width:w,height:h},reducedMotion:'reduce'});const page=await ctx.newPage()
 await page.goto(SITE+'/',{waitUntil:'networkidle'})
 await page.evaluate(()=>{const f=document.querySelector('[data-product-film]');f.scrollIntoView({block:'center'})})
 await page.waitForFunction(()=>[...document.querySelectorAll('[data-product-film] img')].every(i=>i.complete&&i.naturalWidth))
 await page.waitForTimeout(800)
 await page.screenshot({path:path.join(out,`${prefix}-${w}.png`)})
 await ctx.close()
}
await browser.close()
