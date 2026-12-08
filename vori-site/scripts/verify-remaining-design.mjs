// Items 77–94: rendered geometry, real navigation, prose measure and artwork.
// Run the normal dev server on 4330. For release fixtures, run a second server:
// VORI_RELEASE_PREVIEW=1 pnpm exec astro dev --host 127.0.0.1 --port 4331
import {chromium} from 'playwright'
import AxeBuilder from '@axe-core/playwright'
import assert from 'node:assert/strict'
import {mkdtemp,readFile} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import path from 'node:path'
import routes from '../guide-routes.json' with {type:'json'}
const articles=routes.map(slug=>({slug}))

const origin=process.env.SITE_ORIGIN||'http://localhost:4330'
const preview=process.env.RELEASE_PREVIEW_ORIGIN||'http://127.0.0.1:4331'
const shots=await mkdtemp(path.join(tmpdir(),'vori-remaining-'))
const browser=await chromium.launch()
const context=await browser.newContext({viewport:{width:1440,height:900},reducedMotion:'reduce'})
await context.route('**/*',route=>[origin,preview].includes(new URL(route.request().url()).origin)?route.continue():route.abort())
const page=await context.newPage(),errors=[],art=[]
page.on('pageerror',e=>errors.push(e.message))
page.on('console',m=>{
 // The 404 document correctly returns HTTP 404. It is not a failed asset or
 // a JavaScript error; every other console warning/error still fails the run.
 if(m.text().includes('status of 404')&&new URL(m.location().url||page.url()).pathname==='/404')return
 if(['error','warning'].includes(m.type()))errors.push(m.text())
})
const visit=async(url)=>{await page.goto(url,{waitUntil:'networkidle'});await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}));await page.evaluate(()=>document.fonts.ready)}
const accessibility=async()=>{
 const result=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze()
 assert.deepEqual(result.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)})),[],page.url())
}
// Count characters using individual DOM Ranges, grouping inline code/bold into
// their real line despite small font-baseline differences. Exclude final lines.
const measure=async(selector)=>page.locator(selector).evaluateAll(elements=>elements.flatMap(element=>{
 if(element.textContent.length<180)return []
 const rows=[],height=parseFloat(getComputedStyle(element).lineHeight)
 const walker=document.createTreeWalker(element,NodeFilter.SHOW_TEXT)
 let node
 while(node=walker.nextNode())for(let i=0;i<node.length;i++){
  const range=document.createRange();range.setStart(node,i);range.setEnd(node,i+1)
  const rect=range.getBoundingClientRect();if(!rect.height)continue
  let row=rows.find(row=>Math.abs(row.y-rect.y)<height*.45)
  if(!row){row={y:rect.y,text:''};rows.push(row)}
  row.text+=node.textContent[i]
 }
 return rows.sort((a,b)=>a.y-b.y).slice(0,-1).map(row=>row.text.trim().length)
}))
try {
 for(const width of [1440,1000,744,701,600,390,320]){
  await page.setViewportSize({width,height:900});await visit(origin+'/download')
  const cards=await page.locator('.platform-card').evaluateAll(es=>es.map(e=>({w:e.getBoundingClientRect().width,h:e.getBoundingClientRect().height,padding:getComputedStyle(e).padding,state:e.dataset.availability})))
  assert.equal(cards.length,3)
  for(const card of cards){assert.ok(card.w>=200);assert.equal(card.state,'invite-only');assert.ok(Math.abs(card.w-cards[0].w)<1);assert.ok(Math.abs(card.h-cards[0].h)<1);assert.equal(card.padding,cards[0].padding)}
  assert.equal(await page.locator('.platform-card [aria-disabled],.invite-tooltip,.platform-action:empty').count(),0)
  assert.equal(await page.locator('.mobile-platforms .platform-card').count(),0)
  assert.equal(await page.locator('.mobile-platforms [role=img]').count(),1)
  assert.equal(await page.locator('.platform-card').evaluateAll(es=>es.every(e=>{const p=e.querySelector('.platform-card-copy').getBoundingClientRect(),b=e.getBoundingClientRect();return p.left>=b.left&&p.right<=b.right})),true)
  for(const link of await page.locator('.platform-action,.mobile-platforms [data-access-link]').all()){
   await link.click();assert.equal(await page.evaluate(()=>document.activeElement.id),'beta-email')
   const top=await page.locator('#request-access').evaluate(e=>e.getBoundingClientRect().top)
   assert.ok(top>=76&&top<115,`Form landing at ${top}`)
  }
  assert.equal(await page.locator('.nav-download').getAttribute('href'),'#request-access')
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width)
  if([1440,390].includes(width)){await accessibility();await page.evaluate(()=>{document.activeElement.blur();scrollTo({top:0,behavior:'instant'})});await page.mouse.move(0,0);await page.screenshot({path:path.join(shots,`download-${width}.png`),fullPage:true})}
 }
 console.log('Download: equal 3/2/1 cards, distinct artwork, mobile explanation, live focus routing, accessibility and no overflow passed.')
 const lengths=[]
 for(const width of [1440,390]){
  await page.setViewportSize({width,height:width===390?844:900})
  for(const article of articles){
   await visit(origin+'/guide/'+article.slug)
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width,article.slug)
   assert.equal(await page.locator('.guide-reader').evaluate(e=>getComputedStyle(e).overflowY),'visible')
   assert.equal(await page.locator('.lesson-context').getAttribute('open'),'')
   assert.equal(await page.locator('.lesson-header [role=img]').count(),1)
   const headings=await page.locator('.lesson-body h1,.lesson-body h2').evaluateAll(es=>es.map(e=>({x:e.getBoundingClientRect().x,size:getComputedStyle(e).fontSize,rank:e.tagName})))
   assert.ok(headings.every(h=>Math.abs(h.x-headings[0].x)<1),article.slug+' heading edges')
   assert.equal(new Set(headings.filter(h=>h.rank==='H2').map(h=>h.size)).size,1,article.slug+' section rank')
   assert.equal(await page.locator('.scene-object').evaluateAll(es=>es.every(e=>getComputedStyle(e).animationName==='none')),true)
   if(width===1440){
    const lineLengths=await measure('.lesson-section p,.lesson-note li,.lesson-example>p,.reference-section>p')
    lengths.push(...lineLengths)
    art.push({slug:article.slug,html:await page.locator('.lesson-header .scene-artwork').evaluate(e=>e.outerHTML)})
    for(const link of await page.locator('[data-section-link]').all()){
     const id=await link.getAttribute('data-section-link')
     assert.equal(await page.locator(`[id="${id}"]`).count(),1)
     await link.click();await page.waitForTimeout(70)
     const target=page.locator(`[id="${id}"]`)
     const y=await target.evaluate(e=>e.getBoundingClientRect().top)
     assert.ok(y>=100&&y<115,article.slug+' #'+id+' landing '+y)
     assert.equal(await link.getAttribute('aria-current'),'location',article.slug+' #'+id+' scroll spy')
    }
   }
   await accessibility()
   await page.evaluate(()=>scrollTo({top:0,behavior:'instant'}))
   await page.screenshot({path:path.join(shots,`${article.slug}-${width}.png`)})
  }
 }
 const sorted=lengths.filter(n=>n>40).sort((a,b)=>a-b)
 const median=sorted[Math.floor(sorted.length*.5)],p90=sorted[Math.floor(sorted.length*.9)]
 assert.ok(median>=60&&median<=75,`Lesson line median ${median}`)
 assert.ok(p90<=75,`Lesson 90th percentile ${p90}`)
 console.log(`Lessons: all fifteen, all contents anchors, shared heading edges, native scrolling, reduced-motion stills, accessibility; line median ${median}, p90 ${p90}.`)
 // Exercise real motion as well as the instant reduced-motion anchor checks.
 await page.setViewportSize({width:1440,height:900})
 await page.emulateMedia({reducedMotion:'no-preference'})
 await visit(origin+'/guide/conversation')
 const floatTime=()=>page.locator('.lesson-header .scene-object').first().evaluate(e=>e.getAnimations()[0]?.currentTime)
 const firstFloat=await floatTime();await page.waitForTimeout(100)
 assert.ok((await floatTime())>firstFloat,'The lesson illustration should float when motion is allowed')
 await page.locator('[data-section-link="notes"]').click()
 await page.waitForTimeout(80)
 const during=await page.evaluate(()=>scrollY)
 await page.waitForFunction(()=>Math.abs(document.querySelector('#notes').getBoundingClientRect().top-104)<2)
 assert.ok(during>0&&during<(await page.evaluate(()=>scrollY)),'The document anchor must animate through intermediate positions')
 assert.equal(await page.locator('[data-section-link="notes"]').getAttribute('aria-current'),'location')
 await page.emulateMedia({reducedMotion:'reduce'})
 assert.equal(await page.locator('.scene-object').evaluateAll(es=>es.every(e=>e.getAnimations().length===0)),true,'Reduced motion must stop illustration animation, not slow it')
 await page.locator('[data-section-link="steps"]').click()
 assert.ok(Math.abs((await page.locator('#steps').boundingBox()).y-104)<2,'Reduced-motion navigation must land immediately')
 console.log('Live motion: smooth document anchors, scroll spy and illustration float; reduced motion stops both immediately.')
 // One contact sheet for visually comparing the fifteen different scenes.
 await page.setViewportSize({width:1440,height:1300});await visit(origin+'/guide/quickstart')
 await page.evaluate(art=>{document.body.innerHTML='<main class="art-review" style="display:grid;grid-template-columns:repeat(4,1fr);gap:12px;padding:24px">'+art.map(a=>'<section><p>'+a.slug+'</p>'+a.html+'</section>').join('')+'</main>'},art)
 await page.screenshot({path:path.join(shots,'all-lesson-scenes.png'),fullPage:true})
 for(const width of [1440,390]){
  await page.setViewportSize({width,height:width===390?844:900})
  for(const route of ['404','contact','privacy','terms','privacy/v1','terms/v1','releases','account']){
   await visit(origin+'/'+route)
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width,route)
   if(route.startsWith('privacy')||route.startsWith('terms')){
    const edges=await page.locator('h1,.legal-copy h2,.legal-copy h3').evaluateAll(es=>es.map(e=>e.getBoundingClientRect().x))
    assert.ok(edges.every(x=>Math.abs(x-edges[0])<1),route+' legal edges')
    if(width===1440){const values=(await measure('.legal-copy p')).filter(n=>n>40).sort((a,b)=>a-b);const p90=values[Math.floor(values.length*.9)];assert.ok(p90>=60&&p90<=75,`${route} p90 ${p90}`);console.log(`${route}: prose p90 ${p90} characters`)}
   }
   if(route==='releases')assert.ok(Math.abs((await page.locator('.release-empty h2').boundingBox()).x-(await page.locator('h1').boundingBox()).x)<1)
   if(route==='404'){assert.deepEqual(await page.locator('.recovery-routes a').evaluateAll(es=>es.map(e=>e.getAttribute('href'))),['/','/guide','/download']);assert.match(await page.locator('.page-intro p').textContent(),/your message was not sent/)}
   if(route==='contact'){assert.equal(await page.locator('.contact-copy>div:empty').count(),0);assert.equal(await page.locator('form').getAttribute('method'),'post');assert.match(await page.locator('form').getAttribute('action'),/\/api\/website\/enquiries$/)}
   await accessibility();await page.screenshot({path:path.join(shots,`${route.replaceAll('/','-')}-${width}.png`)})
   if(route==='account'&&width===1440){try{assert.deepEqual(await readFile(path.join(shots,'account-1440.png')),await readFile('/tmp/vori-before-account.png'))}catch(error){if(error.code!=='ENOENT')throw error}}
  }
 }
 for(const width of [1440,390]){
  await page.setViewportSize({width,height:900});await visit(preview+'/releases')
  assert.equal(await page.locator('.release-entry').count(),2)
  const hrefs=await page.locator('.release-heading h2 a').evaluateAll(es=>es.map(e=>e.getAttribute('href')))
  for(const route of ['/releases',...hrefs]){
   await visit(preview+route);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width)
   assert.equal(await page.locator('.release-platform-title>a').evaluateAll(es=>es.every(e=>e.getAttribute('href')==='/download')),true)
   await accessibility();await page.screenshot({path:path.join(shots,`preview-${route.replaceAll('/','-')}-${width}.png`),fullPage:true})
   await page.locator('[data-copy-checksum]').first().click()
   await page.waitForFunction(()=>document.querySelector('.copy-status').textContent.length>0)
  }
 }
 assert.deepEqual(errors,[])
 console.log('Recovery, contact, legal, empty and populated releases: responsive layout, copy contracts and checksum action passed. Account screenshot unchanged.')
 console.log('Screenshots: '+shots)
} finally {await browser.close()}
