// The home hero's phone screenshot: the real vori-web dev app in the app's own
// Light theme (light-iris), with EXAMPLE data only, framed as a phone screen
// shows it. The app gets the 390x790 below a 54pt status bar, as it would on a
// handset with a camera cutout; the status bar (time, signal, Wi-Fi, battery —
// generic OS chrome, nothing from the app) is drawn here and composited on
// top, so the finished screen is a true 390x844 (19.5:9) at 3x. The browser context is sealed — only the dev server's own origin
// is reachable and every socket is refused — so no live server, conversation,
// project, path or hostname can reach the frame; everything shown is seeded
// below. The film (record-product.mjs) is a separate recording and is not
// touched here.
//
//   node vori-site/scripts/capture-hero-phone.mjs      (vori-web dev server on 5173)
//
// It refuses rather than writes if the app's header is not showing the Ginu
// lockup (face, GINU, BETA) at phone width — the image must never be faked.
import {chromium} from 'playwright'
import sharp from 'sharp'
import path from 'node:path'
import {fileURLToPath} from 'node:url'

const APP=process.env.DEV_URL||'http://localhost:5173'
const root=fileURLToPath(new URL('../',import.meta.url))
const out=path.join(root,'src/assets/video/hero-phone-light.png')
const STATUS_PT=54, SCALE=3
const sealed=async ctx=>{await ctx.route('**/*',r=>{const u=new URL(r.request().url());return u.origin===new URL(APP).origin&&!/^\/(ws|audio|attach|lease-check|scratch-img)/.test(u.pathname)?r.continue():r.abort()})}

const browser=await chromium.launch({headless:true})
try{
 const context=await browser.newContext({viewport:{width:390,height:STATUS_PT>0?844-STATUS_PT:844},deviceScaleFactor:3,isMobile:true,hasTouch:true,reducedMotion:'reduce',colorScheme:'light'})
 await sealed(context)
 const page=await context.newPage()
 await page.goto(APP+'/?fixture=voice-thinking',{waitUntil:'networkidle'})
 await page.evaluate(async()=>{
  const {applyPatch,useSession}=await import('/src/store/slices.ts')
  const {useWiredStore}=await import('/src/store/wired.ts')
  const {useView}=await import('/src/store/view.ts')
  useView.getState().set({livingMark:'orbital',theme:'light-iris',frameGradient:false,zoom:1})
  const now=Date.now()/1000,agents={}
  for(const [i,label,status,role,task,question] of [
   [0,'Signup test','running','specialist','Fix the failing signup test.',''],
   [1,'Release notes','running','assistant','Draft the release notes.',''],
   [2,'Checkout review','blocked','reviewer','Review the checkout changes.','The checkout changes are ready. Would you like to review them?'],
   [3,'Pricing page','running','analyst','Compare pricing models for the launch.',''],
  ])agents[label]={label,status,role,model:'Claude Code',task,summary:task,question,spawned_at:now-90-i*20,updated_at:now,blocked_since:question?now-30:0,tool_uses:8+i,dirty_files:i,commits:0,base_branch:'main',tail:[],session_id:'',pid:0,seen_at:0}
  const lines=[
   {kind:'you',text:'Morning. What happened overnight?'},
   {kind:'claude',text:'Two tasks finished: the pricing comparison and the docs pass. One is waiting on you — the checkout changes are ready for review.'},
   {kind:'you',text:'I’ll look at checkout later. Fix the signup test, then draft the release notes.'},
   {kind:'claude',text:'I’ve split that into two tasks and started both. I’ll ask before anything ships.'},
  ]
  // The phone's Live badge counts what needs you, and shows a placeholder dot until the permissions and attention slices have arrived; deliver them (empty) so it reads the blocked task.
  applyPatch('permissions',{pending:[]},2);applyPatch('attention',{pending_consent:{}},2)
  applyPatch('agents',{agents,scratchpad:{}},2)
  applyPatch('session',{...useSession.getState().data,model:'Claude Code',activity:'thinking',activity_detail:'Running the signup test',duration_s:246,started_at:now-246},2)
  applyPatch('conversation',{lines,pending:[],speaking:{},partial:'',turn_active:true,turn_tools:['Running the signup test'],turn_count:4},2)
  useWiredStore.getState().setFromHello({session:2,conversation:2,agents:2,machine:2},['say','mic_mute','speaker_mute','pause','agent_send','feedback_excerpt','feedback_submit'],['level'],{machine:'example-mac'})
 })
 await page.waitForTimeout(1200)
 // The lockup check: all three parts present and visible in the top bar.
 const lockup=await page.evaluate(()=>['[data-ginu-face]','[data-ginu-name]','[data-ginu-beta]'].map(s=>{const el=[...document.querySelectorAll(s)].find(e=>e.getBoundingClientRect().width>0&&getComputedStyle(e).visibility!=='hidden');if(!el)return null;const r=el.getBoundingClientRect();return {s,text:el.textContent,font:getComputedStyle(el).fontFamily,top:Math.round(r.top),left:Math.round(r.left)}}))
 console.log(JSON.stringify(lockup))
 if(await page.evaluate(()=>document.documentElement.getAttribute('data-theme'))!=='light-iris')throw new Error('The app is not in the Light theme; refusing to write a screenshot.')
 if(lockup.some(x=>!x)||!/syncopate/i.test(lockup[1].font))throw new Error('The phone-width header is not rendering the Ginu lockup; refusing to write a screenshot.')
 const app=await page.screenshot()
 // Status bar in the app header's own colour, so the two read as one surface.
 const [r,g,b]=[...await sharp(app).extract({left:4,top:4,width:1,height:1}).raw().toBuffer()]
 const W=390*SCALE,H=STATUS_PT*SCALE,ink='#111111'
 const bar=`<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 390 ${STATUS_PT}">
  <rect width="390" height="${STATUS_PT}" fill="rgb(${r},${g},${b})"/>
  <text x="66" y="36" text-anchor="middle" font-family="Helvetica Neue, Helvetica, Arial, sans-serif" font-weight="600" font-size="17" letter-spacing="-0.3" fill="${ink}">9:41</text>
  <g fill="${ink}" transform="translate(294 23)">
   <rect x="0" y="7" width="3" height="4" rx="1"/><rect x="4.5" y="5" width="3" height="6" rx="1"/><rect x="9" y="2.5" width="3" height="8.5" rx="1"/><rect x="13.5" y="0" width="3" height="11" rx="1"/>
  </g>
  <g fill="none" stroke="${ink}" stroke-width="1.9" stroke-linecap="round" transform="translate(323 22.5)">
   <path d="M1 4.6a10.5 10.5 0 0 1 14 0"/><path d="M3.7 7.4a6.6 6.6 0 0 1 8.6 0"/>
  </g>
  <circle cx="331" cy="33" r="1.7" fill="${ink}"/>
  <g transform="translate(345 22.5)">
   <rect x=".5" y=".5" width="24" height="12" rx="3.6" fill="none" stroke="${ink}" stroke-opacity=".4"/>
   <rect x="2.5" y="2.5" width="17" height="8" rx="2" fill="${ink}"/>
   <path d="M26.2 4.6v3.8a2 2 0 0 0 0-3.8z" fill="${ink}" fill-opacity=".45"/>
  </g>
 </svg>`
 const target=process.env.OUT||out
 await sharp({create:{width:W,height:844*SCALE,channels:3,background:{r,g,b}}})
  .composite([{input:Buffer.from(bar),top:0,left:0},{input:app,top:H,left:0}]).png().toFile(target)
 console.log('wrote',target)
}finally{await browser.close()}
