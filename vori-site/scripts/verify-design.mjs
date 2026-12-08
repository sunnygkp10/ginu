// Browser acceptance checks for the marketing redesign. Item 95's accepted bar waveform replaces withdrawn 46/86 assertions.
import {chromium} from 'playwright'
import AxeBuilder from '@axe-core/playwright'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {readFile,stat,mkdtemp} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const root=path.resolve(fileURLToPath(new URL('../dist/',import.meta.url)))
const shots=await mkdtemp(path.join(tmpdir(),'vori-design-'))
const mime={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm'}
const server=createServer(async(req,res)=>{
 try {
  let file=path.resolve(root,'.'+decodeURIComponent(new URL(req.url,'http://local').pathname))
  if(file!==root&&!file.startsWith(root+path.sep))throw Error('Outside build')
  if((await stat(file)).isDirectory())file=path.join(file,'index.html')
  res.writeHead(200,{'Content-Type':mime[path.extname(file)]||'application/octet-stream'})
  res.end(await readFile(file))
 }catch{res.writeHead(404);res.end('Not found')}
})
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
const origin=`http://127.0.0.1:${server.address().port}`
const browser=await chromium.launch()
const context=await browser.newContext({viewport:{width:1440,height:900},reducedMotion:'reduce'})
await context.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort())
await context.addInitScript(()=>{
 const clear=CanvasRenderingContext2D.prototype.clearRect
 CanvasRenderingContext2D.prototype.clearRect=function(...args){
  if(this.canvas.matches('.pulse-wave'))this.canvas.dataset.paints=String(Number(this.canvas.dataset.paints||0)+1)
  return clear.apply(this,args)
 }
})
const page=await context.newPage()
const errors=[]
page.on('pageerror',error=>errors.push(error.message))
const selected=()=>page.locator('[data-choice][aria-selected=true]').getAttribute('data-choice')
try {
 for(const width of [320,390,768,1024,1440]){
  await page.setViewportSize({width,height:900})
  await page.goto(origin,{waitUntil:'networkidle'})
  assert.equal(await page.locator('.voice-sculpture').count(),0)
  assert.equal(await page.locator('.hero-copy [data-voice-pulse][aria-hidden=true] canvas').count(),1)
  assert.equal(await page.locator('[data-voice-pulse] button,[data-voice-pulse] [role=button]').count(),0)
  const voice=await page.locator('[data-voice-pulse]').boundingBox()
  const headline=await page.locator('#hero-heading').boundingBox()
  assert.ok(voice.y+voice.height<=headline.y||voice.y>=headline.y+headline.height,'The accepted waveform stays in its own non-overlapping band')
  assert.ok(voice.width<=480&&voice.height<=60,'Accepted bar-band footprint changed')
  assert.doesNotMatch(await page.locator('.hero-copy .eyebrow').textContent(),/On your Mac/)
  assert.equal(await page.locator('.hero-actions a').evaluate(e=>e.getBoundingClientRect().height>=56),true)
  await page.locator('[data-showcase]').scrollIntoViewIfNeeded()
  const before=await page.locator('.showcase-exhibit').boundingBox()
  for(let i=0;i<6;i++){
   await page.locator('[data-choice]').nth(i).click()
   assert.equal(await selected(),String(i))
   const frame=await page.locator('.showcase-exhibit').boundingBox()
   assert.ok(Math.abs(frame.height-before.height)<1,'Carousel height changed during selection')
   assert.equal(await page.locator(`[data-proof="${i}"]`).getAttribute('aria-hidden'),'false')
   assert.equal(await page.locator('.showcase-proof:not([hidden]) .feature-scene').evaluate(e=>e.clientHeight),330)
  }
  const rail=await page.locator('.showcase-choices').boundingBox()
  const art=await page.locator('.showcase-proof:not([hidden]) .feature-scene').boundingBox()
  assert.ok(rail.x+rail.width<=art.x+1,'Selector must sit beside the illustration')
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`Overflow at ${width}`)
  if(width===390||width===1440){
   const axe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze()
   assert.deepEqual(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)})),[],`home accessibility at ${width}`)
   await page.locator('[data-choice]').first().click()
   await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}))
   await page.screenshot({path:path.join(shots,`home-${width}.png`),fullPage:true})
  }
 }
 // Verify canvas painting, not only an animation-state attribute.
 await page.setViewportSize({width:1440,height:900})
 await page.goto(origin,{waitUntil:'networkidle'})
 const wave=page.locator('.pulse-wave'),pulse=page.locator('[data-voice-pulse]')
 const paints=()=>wave.getAttribute('data-paints')
 const still=await paints()
 await page.waitForTimeout(250)
 assert.equal(await paints(),still,'Reduced motion must stop all waveform painting')
 assert.equal(await wave.evaluate(c=>c.getContext('2d').getImageData(0,0,c.width,c.height).data.some((v,i)=>i%4===3&&v>0)),true,'Resting frame must be visible')
 await page.emulateMedia({reducedMotion:'no-preference'})
 await page.waitForFunction(()=>document.querySelector('[data-voice-pulse]').dataset.pulseMotion==='running')
 const first=await paints(),levels=[]
 for(let i=0;i<8;i++){
  await page.waitForTimeout(140)
  levels.push(await page.locator('[data-hero-glow]').evaluate(e=>parseFloat(e.style.getPropertyValue('--pulse-level'))))
 }
 assert.ok(Number(await paints())>Number(first)+5,'The waveform is not animating')
 assert.ok(Math.max(...levels)-Math.min(...levels)>.15,'Headline glow must follow the voice signal')
 await page.locator('.site-footer').scrollIntoViewIfNeeded()
 await page.waitForFunction(()=>document.querySelector('[data-voice-pulse]').dataset.pulseMotion==='paused')
 const offscreen=await paints()
 await page.waitForTimeout(250)
 assert.equal(await paints(),offscreen,'Off-screen voice kept painting')
 await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}))
 await page.waitForFunction(()=>document.querySelector('[data-voice-pulse]').dataset.pulseMotion==='running')
 // Inject the browser visibility signal to exercise the hidden-tab listener.
 await page.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'))})
 assert.equal(await pulse.getAttribute('data-pulse-motion'),'paused')
 const hidden=await paints()
 await page.waitForTimeout(250)
 assert.equal(await paints(),hidden,'Hidden-tab voice kept painting')
 await page.evaluate(()=>{delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))})
 await page.waitForFunction(()=>document.querySelector('[data-voice-pulse]').dataset.pulseMotion==='running')
 await page.emulateMedia({reducedMotion:'reduce'})
 await page.waitForFunction(()=>document.querySelector('[data-voice-pulse]').dataset.pulseMotion==='paused')
 const reduced=await paints()
 await page.waitForTimeout(250)
 assert.equal(await paints(),reduced,'Changing motion preference must stop the waveform dead')
 console.log('Accepted bar waveform: band placement, live glow and motion stops passed without changing its implementation.')
 await page.setViewportSize({width:1440,height:900})
 await page.goto(origin,{waitUntil:'networkidle'})
 await page.locator('[data-showcase]').scrollIntoViewIfNeeded()
 await page.mouse.move(0,0)
 await page.waitForTimeout(2200)
 assert.equal(await selected(),'0','Reduced motion must not auto-advance')
 await page.emulateMedia({reducedMotion:'no-preference'})
 await page.waitForFunction(()=>document.querySelector('[data-showcase]').hasAttribute('data-auto'))
 await page.waitForFunction(()=>document.querySelector('[data-choice="1"]').getAttribute('aria-selected')==='true')
 await page.locator('.showcase-exhibit').hover()
 const hovered=await selected()
 await page.waitForTimeout(2200)
 assert.equal(await selected(),hovered,'Hover did not pause auto-advance')
 await page.mouse.move(0,0)
 await page.locator('[data-choice]').nth(2).focus()
 const focused=await selected()
 await page.waitForTimeout(2200)
 assert.equal(await selected(),focused,'Keyboard focus did not pause auto-advance')
 await page.keyboard.press('ArrowDown')
 const manual=await selected()
 await page.locator('[data-choice][aria-selected=true]').evaluate(e=>e.blur())
 await page.waitForTimeout(2400)
 assert.equal(await selected(),manual,'Manual navigation must stop auto-advance permanently')
 assert.equal(await page.locator('[data-proof]:not([hidden])').count(),1)
 const metrics=page.locator('[data-metric]').first()
 await metrics.scrollIntoViewIfNeeded()
 await page.waitForFunction(()=>document.querySelector('[data-metric]').hasAttribute('data-metric-visible'))
 assert.notEqual(await metrics.locator('i').first().evaluate(e=>getComputedStyle(e).animationName),'none')
 await page.emulateMedia({reducedMotion:'reduce'})
 assert.ok(await metrics.locator('i').first().evaluate(e=>parseFloat(getComputedStyle(e).animationDuration)<.001))
 assert.deepEqual(errors,[])
 console.log('Home: six stable panels, vertical targets, responsive layout, auto/pause/manual/reduced-motion behavior passed.')
 for(const width of [320,390,768,1024,1440]){
  await page.setViewportSize({width,height:900})
  for(const route of ['faq','guide','download']){
   await page.goto(origin+'/'+route,{waitUntil:'networkidle'})
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${route} overflow at ${width}`)
   if(route==='faq'){
    assert.equal(await page.locator('.faq-item[open]').count(),0,'every FAQ answer starts collapsed')
    const grid=await page.evaluate(()=>[...document.querySelectorAll('main h1,.faq-group h2,.faq-item summary')].map(e=>e.getBoundingClientRect().x))
    assert.ok(grid.every(x=>Math.abs(x-grid[0])<1),'FAQ headings and questions must share one edge')
    assert.ok(await page.evaluate(()=>parseFloat(getComputedStyle(document.querySelector('.faq-item summary')).fontSize)>parseFloat(getComputedStyle(document.querySelector('.faq-group h2')).fontSize)))
   }
   if(route==='guide'){
    const edges=await page.locator('main h2').evaluateAll(es=>es.map(e=>e.getBoundingClientRect().x))
    assert.equal(edges.length,5)
    assert.ok(edges.every(x=>Math.abs(x-edges[0])<1),'Guide section headings do not share an edge')
   }
   if(route==='download'){
    const cards=await page.locator('.platform-card').evaluateAll(es=>es.map(e=>({id:e.dataset.platform,state:e.dataset.availability,w:e.getBoundingClientRect().width,h:e.getBoundingClientRect().height,padding:getComputedStyle(e).padding,art:e.querySelector('.platform-art').getBoundingClientRect().height,mark:e.querySelector('.platform-badge img').getBoundingClientRect().width})))
    assert.deepEqual(cards.map(c=>c.id),['mac','windows','linux'])
    assert.deepEqual(cards.map(c=>c.state),['invite-only','invite-only','invite-only'])
    for(const card of cards){assert.ok(Math.abs(card.w-cards[0].w)<1);assert.ok(Math.abs(card.h-cards[0].h)<1);assert.equal(card.padding,cards[0].padding);assert.equal(card.art,cards[0].art);assert.ok(Math.abs(card.mark-cards[0].mark)<.1)}
    assert.equal(await page.locator('[data-availability=coming] a,[data-availability=coming] button').count(),0)
    assert.equal(await page.locator('#beta-desktop').inputValue(),'')
    assert.equal(await page.locator('#beta-mobile').inputValue(),'')
    assert.equal(await page.locator('.platform-action[href="#request-access"]').count(),3)
    await page.locator('.platform-action').first().click()
    assert.equal(await page.evaluate(()=>document.activeElement.id),'beta-email')
    assert.equal(await page.locator('.mobile-platforms [role=img]').count(),1)

   }
   if(width===390||width===1440){
    const axe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze()
    assert.deepEqual(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)})),[],`${route} accessibility at ${width}`)
    await page.screenshot({path:path.join(shots,`${route}-${width}.png`),fullPage:true})
   }
  }
 }
 await page.locator('.site-footer').scrollIntoViewIfNeeded()
 assert.equal(await page.locator('.footer-socials .social-mark').count(),9)
 assert.equal(await page.locator('.footer-socials a:not([href^="mailto:"])').count(),7)
 assert.equal(await page.locator('.footer-mail[href^="mailto:"]').count(),1)
 assert.equal(await page.locator('.footer-colophon a[href^="mailto:"]').count(),1)
 assert.deepEqual(await page.locator('.footer-bottom .visually-hidden').evaluate(e=>({w:e.clientWidth,h:e.clientHeight,clip:getComputedStyle(e).clipPath})),{w:1,h:1,clip:'inset(50%)'})
 await page.emulateMedia({reducedMotion:'no-preference'})
 const footerLink=page.locator('.footer-column a').first()
 await footerLink.hover()
 await page.waitForTimeout(350)
 assert.notEqual(await footerLink.evaluate(e=>getComputedStyle(e).transform),'none')
 await page.goto(origin+'/faq',{waitUntil:'networkidle'})
 const disclosure=page.locator('.faq-item').first(),summary=disclosure.locator('summary')
 await summary.scrollIntoViewIfNeeded()
 const expanded=(await disclosure.boundingBox()).height
 await summary.click()
 await page.waitForTimeout(100)
 const midway=(await disclosure.boundingBox()).height
 assert.ok(midway<expanded&&midway>78,'Disclosure must animate its height, not cut')
 await page.waitForTimeout(650)
 assert.equal(await disclosure.getAttribute('open'),null)
 const restored=await context.newPage()
 await restored.emulateMedia({reducedMotion:'no-preference'})
 await restored.goto(origin,{waitUntil:'networkidle'})
 await restored.evaluate(()=>scrollTo({top:0,behavior:'instant'}))
 await restored.emulateMedia({reducedMotion:'reduce'})
 await restored.locator('[data-section-stepper]').click()
 assert.ok(await restored.evaluate(()=>scrollY)>0,'Section-jump button did not navigate')
 assert.equal(await restored.evaluate(()=>document.activeElement?.hasAttribute('data-step-target')),true)
 await restored.evaluate(()=>scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'}))
 await restored.waitForFunction(()=>document.querySelector('[data-section-stepper]').dataset.direction==='up')
 await restored.locator('[data-section-stepper]').click()
 assert.equal(await restored.evaluate(()=>scrollY),0)
 await restored.close()
 console.log('Restored interactions: count-up, section navigation/focus and configured footer email actions passed.')
 console.log('Footer, FAQ, guide and download: responsive grids, accessibility, heading alignment, disclosure motion and equal platform cards passed.')
 console.log(`Screenshots: ${shots}`)
} finally { await browser.close(); await new Promise(resolve=>server.close(resolve)) }
