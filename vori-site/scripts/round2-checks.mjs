import assert from 'node:assert/strict'
import path from 'node:path'
export async function verifyRound2(page,origin,out,report) {
 await page.setViewportSize({width:1440,height:900})
 // The sculpture's own pixels-change check lived here and is gone with it; see
 // the note in verify-rework.mjs. Everything below covers the attention orbit,
 // which is what the home page actually ships.
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 await page.locator('[data-task-orbit]').scrollIntoViewIfNeeded()
 const started=Date.now(),attentionStates=[]
 for(const stage of ['0','1','2']){
  await page.waitForFunction(stage=>document.querySelector('[data-task-orbit]').dataset.attentionStage===stage,stage,{timeout:5500})
  attentionStates.push({stage,elapsedMs:Date.now()-started,message:await page.locator('[data-attention-message]').innerText()})
  await page.locator('[data-task-orbit]').screenshot({path:path.join(out,`attention-stage-${stage}.png`)})
 }
 assert.ok(attentionStates[2].elapsedMs<5500,'Attention does not explain the decision within five seconds')
 const layout=await page.locator('[data-attention-task]').evaluateAll(tasks=>tasks.map(task=>[task.offsetTop,task.offsetHeight]))
 // The home page carries no pause control for the orbit or the stories
 // (VoicePulse.astro). What replaces it is reduced motion: the sequence settles
 // on its final state and holds it, and the illustrations stop outright.
 await page.emulateMedia({reducedMotion:'reduce'})
 await page.waitForFunction(()=>document.querySelector('[data-task-orbit]').getAttribute('data-orbit-motion')==='paused')
 assert.equal(await page.locator('[data-task-orbit]').getAttribute('data-attention-stage'),'2','Reduced motion does not settle the orbit on its final state')
 await page.waitForTimeout(1000)
 assert.equal(await page.locator('[data-task-orbit]').getAttribute('data-attention-stage'),'2','The held attention stage moved')
 assert.deepEqual(await page.locator('[data-attention-task]').evaluateAll(tasks=>tasks.map(task=>[task.offsetTop,task.offsetHeight])),layout)
 report.interactions.push({attentionStates,reducedMotionHoldsState:true})
 // Both of these used to sit on the home page. `dreamer` moved: MemoryDream is
 // rendered by the guide article whose section asks for the memory-dream
 // visual, so /guide/memory is where it lives now and where this checks it.
 // `extensions` is gone from the build entirely — HomeStories.astro is
 // imported by nothing and `data-story="extensions"` appears in no built page
 // — so there is nothing left to assert about it.
 const story=page.locator('[data-story="dreamer"]')
 await page.goto(origin+'/guide/memory',{waitUntil:'networkidle'})
 await story.scrollIntoViewIfNeeded()
 await page.waitForFunction(()=>document.querySelector('[data-story="dreamer"]').dataset.storyMotion==='paused')
 assert.ok(await story.evaluate(el=>el.getAnimations({subtree:true}).every(animation=>animation.playState==='paused'||animation.playState==='finished')))
 await page.emulateMedia({reducedMotion:'no-preference'})
 await story.scrollIntoViewIfNeeded()
 await page.waitForFunction(()=>document.querySelector('[data-story="dreamer"]').dataset.storyMotion==='running')
 report.interactions.push('The dreamer illustration runs when visible and stops outright under reduced motion')
 await page.goto(origin+'/',{waitUntil:'networkidle'})
 await page.locator('.site-footer').scrollIntoViewIfNeeded()
 assert.equal(await page.locator('.footer-socials a[rel~=me]').count(),7,'Every live Ginu account is a real link')
 // GitHub and Discord stay inert, labelled Coming soon.
 assert.equal(await page.locator('.social-pending').count(),2)
 assert.equal(await page.locator('.footer-socials a.footer-mail').count(),1,'The routed address keeps its mail mark')
 const {support_email}=await (await import('node:fs/promises')).readFile(new URL('../entity.json',import.meta.url),'utf8').then(JSON.parse)
 assert.equal(await page.locator('.footer-bottom a').innerText(),support_email)
 // Desktop only, and measured against the sticky site header rather than the
 // reader. Two things changed in 1c3de221 "turn the guide into reference":
 // the duplicate mobile contents list went ("Remove duplicate contents"), so
 // `.lesson-contents-inline` matches nothing at 390px and there is no
 // section-link navigation left to exercise there; and with native scrolling
 // the reader's top drifts with the page (-3780px at this scroll position),
 // so "the section landed near the top of the reader" stopped meaning
 // anything. What it was really checking is that a clicked section comes to
 // rest just under the sticky header instead of behind it, which is what this
 // asserts now.
 {
  const width=1440
  await page.setViewportSize({width,height:844});await page.goto(origin+'/guide/extensions',{waitUntil:'networkidle'})
  // Document coordinates, not viewport ones: clicking a section link scrolls
  // the page, so a viewport-relative `y` changes by thousands of pixels
  // without the frame having moved at all. Height is excluded for the reason
  // given in verify-rework.mjs — the frame grows with its article now.
  const frameBox=selector=>page.evaluate(sel=>{
   const {x,y,width}=document.querySelector(sel).getBoundingClientRect()
   return {x,documentY:Math.round(y+window.scrollY),width}
  },selector)
  const fixed=await frameBox('.tutorial-frame')
  const selector='.lesson-contents'
  await page.locator(`${selector} [data-section-link="automation"]`).click()
  await page.waitForFunction(selector=>{
   const header=document.querySelector('.site-header').getBoundingClientRect(),section=document.querySelector('#automation').getBoundingClientRect()
   return document.querySelector(`${selector} [data-section-link="automation"]`).getAttribute('aria-current')==='location'&&section.top>=header.bottom-1&&section.top<header.bottom+60
  },selector)
  assert.deepEqual(await frameBox('.tutorial-frame'),fixed)
  // The reading-progress indicator went with the completion ceremony in
  // 1c3de221; `[data-reading-progress]` is in no source or built file.
  assert.equal(await page.locator(`${selector} [data-section-link="automation"]`).getAttribute('aria-current'),'location')
  const heading=await page.locator('#automation h2').boundingBox(),header=await page.locator('.site-header').boundingBox()
  assert.ok(heading.y>=header.y+header.height,'Section heading is hidden behind the sticky header')
  await page.screenshot({path:path.join(out,`guide-progress-${width}.png`)})
  assert.equal(await page.locator('.guide-panel-copy').count(),0)
 }
 report.interactions.push('Guide section links land below the sticky header at 1440px without moving the frame')
}
