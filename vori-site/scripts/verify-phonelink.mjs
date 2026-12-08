// Dev-server check for /download: the phone-only "email me the link" form and
// the Copy-click beacon. The enquiry endpoint is intercepted; no mail is sent.
// Usage: node scripts/verify-phonelink.mjs [origin]   (default http://127.0.0.1:4321)
import {chromium} from 'playwright'
import assert from 'node:assert/strict'
const origin=process.argv[2]||'http://127.0.0.1:4321'
const browser=await chromium.launch({headless:true})
async function open(width,height,mobile){
 const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,permissions:['clipboard-read','clipboard-write']})
 const page=await context.newPage(),beacons=[],posts=[]
 await page.route('**/m/install-copy.txt*',route=>{beacons.push(route.request().url());route.fulfill({status:200,body:'ok\n'})})
 await page.route('**/api/website/enquiries',async route=>{posts.push(route.request().postDataJSON());await new Promise(r=>setTimeout(r,1200));route.fulfill({status:200,contentType:'application/json',body:'{"ok":true}'})})
 await page.goto(origin+'/download',{waitUntil:'networkidle'})
 return {page,beacons,posts,context}
}
// Phone width: form is visible, comes first, spins while sending, and posts kind=link.
{
 const {page,posts,context}=await open(390,844,true)
 const form=page.locator('[data-enquiry=link]')
 assert.ok(await form.isVisible(),'link form visible at phone width')
 const formTop=(await page.locator('#email-link').boundingBox()).y,cardTop=(await page.locator('.get-card').boundingBox()).y
 assert.ok(formTop<cardTop,'email option is above the install card')
 await form.locator('input[name=email]').fill('not-an-email')
 await form.locator('button[type=submit]').click()
 assert.match(await form.locator('.field-error').first().textContent(),/email/i,'bad address refused client-side')
 assert.equal(posts.length,0)
 await form.locator('input[name=email]').fill('visitor@example.com')
 await form.locator('button[type=submit]').click()
 await page.waitForSelector('[data-enquiry=link][aria-busy=true]')
 assert.ok(await form.locator('.spinner').isVisible(),'spinner visible while sending')
 assert.equal(await form.locator('button[type=submit]').isDisabled(),true)
 await form.scrollIntoViewIfNeeded();assert.equal(await form.locator('button svg').first().isVisible(),false,'arrow swaps for spinner')
 await page.screenshot({path:'/tmp/phonelink-390-sending.png'})
 await page.waitForSelector('[data-enquiry=link][data-state=success]')
 assert.deepEqual(posts,[{kind:'link',email:'visitor@example.com'}])
 assert.match(await form.locator('[data-result-copy]').textContent(),/visitor@example.com/)
 assert.equal(await form.locator('input[name=email]').inputValue(),'')
 await page.screenshot({path:'/tmp/phonelink-390-done.png'})
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'no horizontal overflow')
 await context.close()
}
// Desktop width: no email option; Copy fires one beacon per click naming the tab.
{
 const {page,beacons,context}=await open(1280,900,false)
 assert.equal(await page.locator('[data-enquiry=link]').isVisible(),false,'link form hidden on desktop')
 const copy=page.locator('.sub-panel[data-os=macos] [data-install-copy]')
 await copy.click()
 await page.waitForFunction(()=>true);await page.waitForTimeout(300)
 assert.equal(beacons.length,1);assert.match(beacons[0],/\/m\/install-copy\.txt\?os=macos$/)
 await page.locator('label[for=os-windows]').click()
 await page.locator('.sub-panel[data-os=windows] [data-install-copy]').click();await page.waitForTimeout(300)
 assert.equal(beacons.length,2);assert.match(beacons[1],/os=windows$/)
 await page.screenshot({path:'/tmp/phonelink-1280.png'})
 await context.close()
}
// A phone visitor who taps Copy on an install command is counted too.
{
 const {page,beacons,context}=await open(390,844,true)
 await page.locator('label[for=top-desktop]').click()
 await page.locator('.sub-panel[data-os=macos] [data-install-copy]').click();await page.waitForTimeout(300)
 assert.equal(beacons.length,1)
 await context.close()
}
await browser.close()
console.log('phonelink: ok')
