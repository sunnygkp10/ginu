import {chromium} from 'playwright'
import {mkdir,writeFile} from 'node:fs/promises'
const out=new URL('../review/round2/',import.meta.url).pathname
await mkdir(out,{recursive:true})
const browser=await chromium.launch({headless:true})
const report=[]
for(const width of [1440,390]){
 const page=await browser.newPage({viewport:{width,height:900}})
 const errors=[];page.on('pageerror',e=>errors.push(e.message))
 for(const [label,route]of [['home','/'],['download','/download'],['contact','/contact'],['guide','/guide/quickstart'],['conversation','/guide/conversation'],['extensions','/guide/extensions'],['memory','/guide/memory']]){
  await page.goto('http://127.0.0.1:4321'+route,{waitUntil:'networkidle'})
  await page.waitForTimeout(750)
  if(label==='home')await page.screenshot({path:`${out}hero-${width}.png`})
  if(label==='home'){
   const height=await page.evaluate(()=>document.body.scrollHeight)
   for(let y=0;y<height;y+=700){await page.evaluate(y=>scrollTo({top:y,behavior:'instant'}),y);await page.waitForTimeout(100)}
   await page.waitForTimeout(750)
   await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}))
  }
  if(label==='home')for(const [name,selector]of [['dreamer','#dreamer'],['extensions-home','#extensions'],['benefits','[data-showcase]'],['attention','[data-task-orbit]'],['footer','[data-site-footer]']]){
   await page.locator(selector).scrollIntoViewIfNeeded();await page.waitForTimeout(850);await page.locator(selector).screenshot({style:".site-header { visibility:hidden!important }",path:`${out}${name}-${width}.png`})
  }
  await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}))
  await page.screenshot({path:`${out}${label}-${width}.png`,fullPage:label==='home'})
  report.push({label,width,errors:[...errors],dimensions:await page.evaluate(()=>({viewport:innerWidth,document:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth,header:document.querySelector('.site-header')?.getBoundingClientRect().toJSON(),font:getComputedStyle(document.body).fontFamily,headingFont:getComputedStyle(document.querySelector("h1")).fontFamily}))})
 }
 await page.close()
}
await writeFile(`${out}first-capture.json`,JSON.stringify(report,null,2)+'\n')
await browser.close()
console.log(JSON.stringify(report))
