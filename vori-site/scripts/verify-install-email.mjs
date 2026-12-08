// Dev-server check for /download's optional desktop email field (kind=install)
// and that it never stands between a visitor and the install command.
// Needs a dev server started with VORI_SITE_INSTALL_EMAIL=1; pass a second
// origin with the flag off to check the field is absent there.
// Usage: node scripts/verify-install-email.mjs <flag-on origin> [flag-off origin] [shots dir]
import {chromium} from 'playwright'
import assert from 'node:assert/strict'
const [on='http://127.0.0.1:4321',off,shots]=process.argv.slice(2)
const browser=await chromium.launch({headless:true})
async function open(origin,width,height,mobile,reply={status:200,body:'{"ok":true}'}){
 const context=await browser.newContext({viewport:{width,height},isMobile:mobile,hasTouch:mobile,deviceScaleFactor:2,permissions:['clipboard-read','clipboard-write']})
 const page=await context.newPage(),beacons=[],posts=[]
 await page.route('**/m/install-copy.txt*',route=>{beacons.push(route.request().url());route.fulfill({status:200,body:'ok\n'})})
 await page.route('**/api/website/enquiries',async route=>{posts.push(route.request().postDataJSON());await new Promise(r=>setTimeout(r,600));route.fulfill({status:reply.status,contentType:'application/json',body:reply.body})})
 await page.goto(origin+'/download',{waitUntil:'networkidle'})
 return {page,beacons,posts,context}
}
const shot=async(page,name,locator)=>{if(shots)await (locator??page).screenshot({path:`${shots}/${name}`})}
// Desktop: Copy works with the field left empty — the field is never a gate.
{
 const {page,beacons,posts,context}=await open(on,1440,900,false)
 const form=page.locator('[data-enquiry=install]')
 assert.ok(await form.isVisible(),'install field visible at desktop width')
 await shot(page,'desktop-1440-install-field.png')
 await page.locator('.sub-panel[data-os=macos] [data-install-copy]').click();await page.waitForTimeout(300)
 assert.equal(beacons.length,1,'Copy works with the email left empty')
 assert.equal(await page.evaluate(()=>navigator.clipboard.readText()),'curl -fsSL https://get.ginu.ai | sh')
 assert.equal(posts.length,0,'copying posts nothing')
 // Bad address refused client-side; nothing sent.
 await form.locator('input[name=email]').fill('not-an-email');await form.locator('button[type=submit]').click()
 assert.match(await form.locator('.field-error').textContent(),/email/i);assert.equal(posts.length,0)
 // Good address: the tab the visitor is on goes with it.
 await page.locator('label[for=os-windows]').click()
 assert.ok(await form.isVisible(),'the field stays when the OS tab changes')
 await form.locator('input[name=email]').fill('Visitor@Example.com');await form.locator('button[type=submit]').click()
 await page.waitForSelector('[data-enquiry=install][aria-busy=true]')
 await page.waitForSelector('[data-enquiry=install][data-state=success]')
 assert.deepEqual(posts,[{kind:'install',email:'Visitor@Example.com',consentVersion:'install-email-v1',os:'windows'}])
 assert.match(await form.locator('.form-result').textContent(),/Thanks, noted\. Now copy the command below\./)
 assert.ok(await page.locator('.sub-panel[data-os=windows] code').isVisible(),'command still on screen after sending')
 await page.waitForTimeout(400);await shot(page,'desktop-1440-install-sent.png',page.locator('.get-card'))
 await context.close()
}
// A failed send says so, keeps the address, and still points at the command.
{
 const {page,context}=await open(on,1440,900,false,{status:429,body:'{"ok":false,"error":"rate limited"}'})
 const form=page.locator('[data-enquiry=install]')
 await form.locator('input[name=email]').fill('visitor@example.com');await form.locator('button[type=submit]').click()
 await page.waitForSelector('[data-enquiry=install][data-state=error]')
 assert.match(await form.locator('.form-result').textContent(),/just copy the command below/)
 assert.equal(await form.locator('input[name=email]').inputValue(),'visitor@example.com')
 await page.waitForTimeout(400);await shot(page,'desktop-1440-install-error.png',page.locator('.get-card'))
 await context.close()
}
// Phone width: the phone's own link form is the one email ask; this one is hidden, QR flows intact.
{
 const {page,context}=await open(on,390,844,true)
 assert.equal(await page.locator('[data-enquiry=install]').isVisible(),false,'install field hidden at phone width')
 assert.ok(await page.locator('[data-enquiry=link]').isVisible())
 await page.locator('label[for=top-mobile]').click()
 assert.ok(await page.locator('.sub-panel[data-mob=ios]').isVisible(),'iOS panel still opens')
 await page.locator('label[for=mob-android]').click()
 assert.ok(await page.locator('.step[data-step="1"] .step-button').isVisible(),'Android step button still shown on a phone')
 assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'no horizontal overflow')
 await context.close()
}
// Flag off: no field, no install posts possible.
if(off){
 const {page,context}=await open(off,1440,900,false)
 assert.equal(await page.locator('[data-enquiry=install]').count(),0,'field absent with the flag off')
 await context.close()
}
await browser.close()
console.log('install-email: ok')
