// Local browser acceptance checks. All form responses are simulated here;
// nothing is submitted to an email service or a deployed backend.
import {verifyRound2} from './round2-checks.mjs'
import {chromium} from 'playwright'
import AxeBuilder from '@axe-core/playwright'
import assert from 'node:assert/strict'
import {createServer} from 'node:http'
import {readFile,stat,mkdir,writeFile} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
import {htmlFiles} from './lib/scan.mjs'
const root=fileURLToPath(new URL('../',import.meta.url)),out=path.join(root,'review/round2')
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.png':'image/png','.svg':'image/svg+xml','.woff2':'font/woff2','.webm':'video/webm','.xml':'application/xml','.txt':'text/plain'}
const server=createServer(async(req,res)=>{try{
 const url=new URL(req.url,'http://local'),relative=decodeURIComponent(url.pathname),base=path.join(root,'dist')
 let file=path.resolve(base,'.'+relative)
 if(!file.startsWith(base+path.sep)&&file!==base)throw new Error('Outside output')
 if((await stat(file)).isDirectory())file=path.join(file,'index.html')
 const bytes=await readFile(file)
 res.writeHead(200,{'Content-Type':types[path.extname(file)]||'application/octet-stream','Content-Security-Policy':"default-src 'self'; frame-ancestors 'none'"});res.end(bytes)
}catch{res.writeHead(404);res.end('Not found')}})
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve))
const origin=`http://127.0.0.1:${server.address().port}`
const browser=await chromium.launch({headless:true})
const linkPages=new Map()
const report={pages:[],forms:[],interactions:[],fallbacks:[],errors:[],externalRequests:[]}
const routes=htmlFiles(path.join(root,'dist')).map(file=>file.rel==='index.html'?'/':file.rel==='404.html'?'/404.html':'/'+file.rel.replace(/index.html$/,''))
await mkdir(out,{recursive:true})
const context=await browser.newContext({viewport:{width:1440,height:900}})
await context.route('**/*',route=>{if(new URL(route.request().url()).origin!==origin){report.externalRequests.push(route.request().url());return route.abort()}return route.continue()})
const page=await context.newPage()
page.on('pageerror',error=>report.errors.push(error.message))
page.on('console',msg=>{if(msg.type()==='error'&&msg.text().includes('Content Security Policy'))report.errors.push(msg.text())})
try{
 for(const width of (process.argv.includes('--interactions-only')?[]:[320,390,768,1024,1440])){
  await page.setViewportSize({width,height:900})
  let headerBaseline
  for(const route of routes){
   await page.goto(origin+route,{waitUntil:'networkidle'})
   const result=await page.evaluate(()=>{
    const header=document.querySelector('.site-header').getBoundingClientRect(),nav=document.querySelector('.header-inner').getBoundingClientRect()
    return {viewport:innerWidth,overflow:document.documentElement.scrollWidth>innerWidth,header:{x:header.x,y:header.y,width:header.width,height:header.height,innerX:nav.x,innerWidth:nav.width},footer:document.querySelectorAll('.site-footer').length,font:getComputedStyle(document.body).fontFamily,heading:getComputedStyle(document.querySelector('h1')).fontFamily,wordmark:getComputedStyle(document.querySelector('.brand-name')).fontFamily}
   })
   if(!headerBaseline)headerBaseline=result.header
   assert.deepEqual(result.header,headerBaseline,`Header changed on ${route} at ${width}`)
   assert.equal(result.overflow,false,`Horizontal overflow on ${route} at ${width}`)
   assert.equal(result.footer,1);assert.match(result.font,/Instrument Sans/);assert.match(result.heading,/Bricolage/);assert.equal(result.viewport,width);assert.match(result.wordmark,/Syncopate/)
   const entry={route,width,...result}
   if(width===1440)linkPages.set(route.replace(/\/$/,'')||'/',await page.evaluate(()=>({ids:[...document.querySelectorAll('[id]')].map(n=>n.id),links:[...document.querySelectorAll('a[href]')].map(a=>a.getAttribute('href'))})))
   if(width===390||width===1440){await page.emulateMedia({reducedMotion:'reduce'});const axe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();entry.violations=axe.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.map(n=>({target:n.target,summary:n.failureSummary}))}));await page.emulateMedia({reducedMotion:'no-preference'})}
   report.pages.push(entry)
  }
  console.log(`Routes checked at ${width}px`)
 }
 for(const [route,entry]of linkPages){for(const href of entry.links){const url=new URL(href,origin+route);if(url.origin!==origin)continue;const target=linkPages.get(url.pathname.replace(/\/$/,'')||'/');if(target){if(url.hash)assert.ok(target.ids.includes(decodeURIComponent(url.hash.slice(1))),`Missing fragment ${href} from ${route}`)}else{assert.equal((await page.request.get(url.href)).status(),200,`Broken local link ${href} from ${route}`)}}}
 report.localLinksChecked=linkPages.size>0
 await page.setViewportSize({width:1440,height:900})
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 await page.locator('[data-product-film]').scrollIntoViewIfNeeded()
 await page.waitForFunction(()=>document.querySelector('video').currentTime>1&& !document.querySelector('video').paused)
 await page.locator('[data-film-pause]').click();assert.equal(await page.locator('video').evaluate(v=>v.paused),true)
 await page.locator('[data-film-pause]').click()
 report.interactions.push('Real product video plays and its pause/play control works')
 const showcase=page.locator('[data-showcase]');await showcase.scrollIntoViewIfNeeded()
 const before=await page.locator('.showcase-exhibit').boundingBox()
 for(let i=0;i<6;i++){await page.locator('[data-choice]').nth(i).click();const after=await page.locator('.showcase-exhibit').boundingBox();assert.ok(Math.abs(after.height-before.height)<1,'Benefit selection changes layout height');assert.equal(await page.locator(`[data-proof="${i}"]`).getAttribute('hidden'),null)}
 await page.locator('[data-choice]').first().click();await page.keyboard.press('ArrowDown');assert.equal(await page.locator('[data-choice]').nth(1).getAttribute('aria-selected'),'true')
 // The WebGL sculpture this used to drive is gone from the design: nothing
 // imports VoiceSculpture.astro, `data-sculpture` appears in no source or
 // built file, and the newer scripts/verify-design.mjs asserts
 // `.voice-sculpture` is absent. Its three checks here — motion running,
 // canvas pixels changing, WEBGL_lose_context recovery — waited 30s for an
 // element that cannot exist and then threw, which killed this script at this
 // line and took everything below it, plus the whole of round2-checks.mjs,
 // dark with it. Removed rather than skipped, because a check for a deleted
 // component has nothing left to protect.
 // The home page deliberately carries no pause control for the orbit or the
 // pulse; see VoicePulse.astro. The film is the only one left, so an added
 // control is a regression rather than a convenience.
 assert.equal(await page.locator('.motion-control:not([data-film-pause])').count(),0,'The home page gained a motion pause control')
 report.interactions.push('Six benefit tabs keep their frame and support arrow keys')
 const cardSizes=await page.locator('[data-card]').evaluateAll(nodes=>nodes.map(n=>({height:n.getBoundingClientRect().height,top:n.offsetTop})))
 for(const card of await page.locator('[data-card]').all()){await card.hover();await page.waitForTimeout(280)}
 assert.deepEqual(await page.locator('[data-card]').evaluateAll(nodes=>nodes.map(n=>({height:n.getBoundingClientRect().height,top:n.offsetTop}))),cardSizes)
 report.interactions.push('All four feature cards keep their layout during hover')
 // Height is deliberately NOT compared. 481aaaad "Give guide lessons native
 // scrolling and illustrated reading layouts" replaced the fixed-height frame
 // with an internally scrolling reader by one that grows with its article —
 // `.tutorial-frame` carries no height rule at all now — so quickstart at
 // 3836px and conversation at 6466px is the design working, not a regression.
 // What still matters, and is what this check was for, is that the frame does
 // not shift or resize sideways when you move between articles.
 const frameBox=locator=>locator.boundingBox().then(({x,y,width})=>({x,y,width}))
 await page.goto(origin+'/guide/quickstart',{waitUntil:'networkidle'});const frameBefore=await frameBox(page.locator('.tutorial-frame')),readerBefore=await frameBox(page.locator('.guide-reader'))
 // The completion ceremony is gone by decision, not by accident: 1c3de221
 // "site: turn the guide into reference" removed "duplicate contents, progress
 // and completion ceremony" outright, and neither `[data-complete]` nor
 // `[data-done]` survives anywhere in src/ or dist/. The frame-stability half
 // of this check is still real and still runs.
 await page.locator('.course-rail a[href="/guide/conversation"]').click();await page.waitForLoadState('networkidle')
 assert.deepEqual(await frameBox(page.locator('.tutorial-frame')),frameBefore);assert.deepEqual(await frameBox(page.locator('.guide-reader')),readerBefore)
 report.interactions.push('Tutorial frame is stable across navigation')
 const pipelineProgress=[]
 // Scroll the window, not `.guide-reader`. Since 481aaaad the reader is not its
 // own scroll container — the page scrolls — so `reader.scrollTo` moved
 // nothing, the pipeline never advanced, and this read as "Pipeline did not
 // travel with scroll" when the pipeline was fine and the scrolling was not.
 for(const index of [0,2,5]){await page.evaluate(i=>{const stage=document.querySelector(`[data-journey-stage="${i}"]`);window.scrollTo({top:window.scrollY+stage.getBoundingClientRect().top-65,behavior:'instant'})},index);await page.waitForTimeout(300);pipelineProgress.push(await page.locator('[data-pipeline]').getAttribute('data-progress'));await page.screenshot({path:path.join(out,`pipeline-stage-${index}.png`)})}
 assert.ok(Number(pipelineProgress[2])>Number(pipelineProgress[0])+3,'Pipeline did not travel with scroll');report.interactions.push({pipelineProgress})
 await page.locator('[data-journey-pause]').click()
 const frozen=await page.locator('[data-plane="5"]').getAttribute('style')
 await page.evaluate(()=>window.scrollBy({top:-200,behavior:'instant'}))
 await page.waitForTimeout(100);assert.equal(await page.locator('[data-plane="5"]').getAttribute('style'),frozen)
 await page.locator('[data-journey-pause]').click()
 report.interactions.push('Pipeline pause holds depth transforms while the text remains scrollable')
 await page.setViewportSize({width:390,height:844});await page.goto(origin+'/faq',{waitUntil:'networkidle'})
 const mobileHeader=await page.locator('.site-header').boundingBox();await page.locator('.menu-toggle').click();await page.waitForFunction(()=>document.querySelector('.menu-toggle').getAttribute('aria-expanded')==='true');await page.waitForTimeout(280);await page.screenshot({path:path.join(out,'mobile-menu.png')});await page.keyboard.press('Escape');await page.waitForFunction(()=>document.querySelector('.menu-toggle').getAttribute('aria-expanded')==='false');assert.deepEqual(await page.locator('.site-header').boundingBox(),mobileHeader)
 await page.locator('.menu-toggle').click();await page.locator('#mobile-navigation a[href="/contact"]').click();await page.waitForLoadState('networkidle');assert.match(page.url(),/contact/);report.interactions.push('Mobile menu opens, closes with Escape and navigates without moving the header')
 await verifyRound2(page,origin,out,report)
 for(const kind of ['beta','contact']){
  const route=kind==='beta'?'/download':'/contact'
  // "Desktop platform preference", not "Desktop platform": EnquiryForm
  // deliberately overrides the config label for that one field, alongside the
  // note saying it records a preference rather than requesting a published
  // build. Mobile keeps its config label.
  const pickPlatforms=async()=>{if(kind==='beta'){await page.getByLabel('Desktop platform preference',{exact:true}).selectOption('mac');await page.getByLabel('Mobile platform',{exact:true}).selectOption('android')}}
  await page.goto(origin+route,{waitUntil:'networkidle'});await page.locator('[data-enquiry] button[type=submit]').click();assert.ok(await page.locator('[aria-invalid=true]').count()>0)
  if(kind==='beta')assert.deepEqual(await page.locator('[data-enquiry] [aria-invalid=true]').evaluateAll(els=>els.map(el=>el.name).sort()),['desktop','email','mobile'])
  if(kind==='contact'){await page.getByLabel('Name',{exact:true}).fill('Website fixture');await page.getByLabel('Message',{exact:true}).fill('A simulated support request for local browser testing.')}
  await page.getByLabel('Email address',{exact:true}).fill('invalid');await page.locator('[data-enquiry] button[type=submit]').click();assert.equal(await page.getByLabel('Email address',{exact:true}).getAttribute('aria-invalid'),'true')
  await page.getByLabel('Email address',{exact:true}).fill('fixture@example.test');await pickPlatforms()
  let requests=0,payload,respond
  await page.route('**/api/website/enquiries',async route=>{requests++;payload=route.request().postDataJSON();await new Promise(resolve=>respond=resolve);await route.fulfill({status:200,contentType:'application/json',body:'{"ok":true}'})})
  await page.locator('[data-enquiry] button[type=submit]').click();assert.equal(await page.locator('[data-enquiry]').getAttribute('aria-busy'),'true');assert.equal(await page.locator('[data-enquiry] button[type=submit]').isDisabled(),true);await page.locator('[data-enquiry]').evaluate(form=>form.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));assert.equal(requests,1);respond();await page.waitForFunction(()=>document.querySelector('[data-enquiry]').dataset.state==='success');assert.equal(payload.kind,kind);assert.equal(payload.email,'fixture@example.test');if(kind==='beta'){assert.equal(payload.consentVersion,'beta-email-v1');assert.equal(payload.desktop,'mac');assert.equal(payload.mobile,'android')};await page.waitForTimeout(400);const visibleResult=await page.locator('.form-result').boundingBox();assert.ok(visibleResult.y>=68&&visibleResult.y+visibleResult.height<=844,'Submission confirmation is not visible');const formAxe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();assert.equal(formAxe.violations.length,0,'Confirmation accessibility failed');await page.screenshot({path:path.join(out,`${kind}-success.png`)});await page.unroute('**/api/website/enquiries')
  for(const [label,status,body]of [['server-error',500,'{"ok":false}'],['invalid-response',200,'not json']]){
   await page.goto(origin+route,{waitUntil:'networkidle'});if(kind==='contact'){await page.getByLabel('Name',{exact:true}).fill('Website fixture');await page.getByLabel('Message',{exact:true}).fill('A simulated support request for local browser testing.')}
   await page.getByLabel('Email address',{exact:true}).fill('fixture@example.test');await pickPlatforms();await page.route('**/api/website/enquiries',r=>r.fulfill({status,contentType:'application/json',body}));await page.locator('[data-enquiry] button[type=submit]').click();await page.waitForFunction(()=>document.querySelector('[data-enquiry]').dataset.state==='error');assert.equal(await page.getByLabel('Email address',{exact:true}).inputValue(),'fixture@example.test');assert.match(await page.locator('.form-result').innerText(),/email us/);await page.unroute('**/api/website/enquiries');report.forms.push(`${kind}: ${label} keeps entered details and offers email`)
  }
  await page.goto(origin+route,{waitUntil:'networkidle'})
  if(kind==='contact'){await page.getByLabel('Name',{exact:true}).fill('Website fixture');await page.getByLabel('Message',{exact:true}).fill('A simulated support request for local browser testing.')}
  await page.getByLabel('Email address',{exact:true}).fill('fixture@example.test');await pickPlatforms()
  await page.locator('[data-enquiry]').evaluate(form=>form.dataset.timeout='100')
  await page.route('**/api/website/enquiries',async r=>{await new Promise(resolve=>setTimeout(resolve,250));try{await r.fulfill({status:200,contentType:'application/json',body:'{"ok":true}'})}catch{}})
  await page.locator('[data-enquiry] button[type=submit]').click();await page.waitForFunction(()=>document.querySelector('[data-enquiry]').dataset.state==='error');assert.equal(await page.getByLabel('Email address',{exact:true}).inputValue(),'fixture@example.test');await page.waitForTimeout(200);await page.unroute('**/api/website/enquiries')
  report.forms.push(`${kind}: timeout preserves the request for a retry`)
  report.forms.push(`${kind}: required fields, email validation, sending, duplicate guard and confirmed success`)
 }
 for(const options of [{javaScriptEnabled:false},{reducedMotion:'reduce'}]){
  const fallback=await browser.newContext({...options,viewport:{width:1440,height:900}}),fp=await fallback.newPage()
  await fp.goto(origin+'/',{waitUntil:'networkidle'});assert.equal(await fp.locator('[data-card]').count(),4);assert.equal(await fp.locator('video').evaluate(v=>v.paused),true)
  assert.match(await fp.locator('#dreamer').innerText(),/choose when to run/)
  assert.match(await fp.locator('[data-attention-message]').innerText(),/One decision needs you/)
  assert.equal(await fp.locator('.measurement-table tbody tr').count(),5)
  assert.match(await fp.locator('.measurement-table').innerText(),/about 18× real time/)
  assert.equal(await fp.locator('.metric-headline').count(),4);assert.doesNotMatch(await fp.locator('.metric-cards').innerText(),/faster than typing|fifteen seconds/i)
  if(options.reducedMotion){assert.equal(await fp.locator('[data-task-orbit]').getAttribute('data-orbit-motion'),'paused')}
  await fp.goto(origin+'/guide/conversation',{waitUntil:'networkidle'});assert.equal(await fp.locator('.journey-stage').count(),6);assert.equal(await fp.locator('.journey-scene').isVisible(),false)
  await fp.goto(origin+'/download',{waitUntil:'networkidle'});assert.equal(await fp.locator('form').getAttribute('method'),'post');assert.equal(await fp.locator('input[type=email]').isVisible(),true);assert.equal(await fp.locator('select[name=desktop]').isVisible(),true);assert.equal(await fp.locator('select[name=mobile]').isVisible(),true)
  report.fallbacks.push(options);await fallback.close()
 }
 report.lab=[]
 for(const width of [390,1440]){
  const lab=await browser.newContext({viewport:{width,height:900}}),lp=await lab.newPage()
  await lp.addInitScript(()=>{window.__voriMetrics={lcp:0,cls:0};new PerformanceObserver(list=>{for(const entry of list.getEntries())window.__voriMetrics.lcp=entry.startTime}).observe({type:'largest-contentful-paint',buffered:true});new PerformanceObserver(list=>{for(const entry of list.getEntries())if(!entry.hadRecentInput)window.__voriMetrics.cls+=entry.value}).observe({type:'layout-shift',buffered:true})})
  await lp.goto(origin+'/',{waitUntil:'networkidle'});await lp.waitForTimeout(500)
  report.lab.push({width,...await lp.evaluate(()=>({...window.__voriMetrics,transferBytes:performance.getEntriesByType('resource').reduce((sum,r)=>sum+r.transferSize,0)})),conditions:'Local Chromium, cold browser context, unthrottled. Lab evidence, not field Core Web Vitals.'})
  await lab.close()
 }
 assert.equal(report.externalRequests.length,0);assert.equal(report.errors.length,0)
 const violations=report.pages.flatMap(p=>(p.violations||[]).map(v=>({route:p.route,width:p.width,...v})))
 report.axeViolations=violations
 await writeFile(path.join(out,process.argv.includes('--interactions-only')?'interaction-verification.json':'verification.json'),JSON.stringify(report,null,2)+'\n')
 assert.equal(violations.length,0,`${violations.length} accessibility violations; see verification.json`)
 console.log(JSON.stringify({routeWidths:report.pages.length,axeRuns:report.pages.filter(p=>p.violations).length,forms:report.forms.length,interactions:report.interactions,fallbacks:report.fallbacks,errors:report.errors}))
}catch(error){report.failure=error.stack;await writeFile(path.join(out,process.argv.includes('--interactions-only')?'interaction-verification.json':'verification.json'),JSON.stringify(report,null,2)+'\n');throw error}
finally{await browser.close();await new Promise(resolve=>server.close(resolve))}
