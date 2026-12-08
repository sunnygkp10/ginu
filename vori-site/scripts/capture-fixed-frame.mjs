// One fixed frame of the product shot, mock data only (vori-web dev server in ?fixture=voice-thinking mode,
// nothing live). Differs from capture-theme-options.mjs in two ways: the window is tall enough that the whole
// left rail shows (Settings, Bug report and the avatar at the foot), and mock audio devices plus a machine
// name are seeded so the voice strip's device picker and the machine selector render as in the real app.
//   node scripts/capture-fixed-frame.mjs [outdir]
// Renders each theme in THEMES, composites it into the home film section at 1440 and 390, then joins the
// themes side by side (fixed-compare-{1440,390}.png). Void was retired into Ginu Dark (`vori`): same near-black
// base and ember accent, plus mint states.
// Needs vori-web dev on APP_URL (default :5392) and the site dev server on SITE_URL (default :4392).
// Env: DESKTOP_H (default 800), PHONE_H (default 600).
import {chromium} from 'playwright'
import {mkdir,readFile} from 'node:fs/promises'
import path from 'node:path'
const out=path.resolve(process.argv[2]||'/tmp/siteshots2')
const THEMES=[['void','vori'],['red','material-red']]
const APP=process.env.APP_URL||'http://localhost:5392',SITE=process.env.SITE_URL||'http://localhost:4392'
const DH=Number(process.env.DESKTOP_H||800),PH=Number(process.env.PHONE_H||600)
await mkdir(path.join(out,'raw'),{recursive:true})
const browser=await chromium.launch()
// The app must never reach a real server: only the dev server's own origin is allowed, sockets are refused.
const sealed=async ctx=>{await ctx.route('**/*',r=>{const u=new URL(r.request().url());return u.origin===new URL(APP).origin&&!/^\/(ws|audio|attach|lease-check|scratch-img)/.test(u.pathname)?r.continue():r.abort()})}
const dev=(id,name,transport,is_default)=>({id,name,transport,is_default,available:true})
const AUDIO={supported:true,why:'',inputs:[dev('mic-builtin','MacBook Pro Microphone','built-in',true),dev('mic-airpods','AirPods Pro','bluetooth',false)],
 outputs:[dev('out-builtin','MacBook Pro Speakers','built-in',true),dev('out-airpods','AirPods Pro','bluetooth',false)],
 selected:{input:null,output:null},in_use:{input:'mic-builtin',output:'out-builtin'},fallback:{},switching:false,blocked:null,audio_home:'local'}
async function shoot(name,theme,width,height){
 const phone=width<600
 const context=await browser.newContext({viewport:{width,height},colorScheme:'dark',reducedMotion:'no-preference'});await sealed(context)
 const page=await context.newPage()
 await page.goto(APP+'/?fixture=voice-thinking',{waitUntil:'networkidle'})
 await page.evaluate(async([theme,phone,audio])=>{
  const {applyPatch,useSession}=await import('/src/store/slices.ts')
  const {useWiredStore}=await import('/src/store/wired.ts')
  const {useView}=await import('/src/store/view.ts')
  useView.getState().set({livingMark:'orbital',theme,frameGradient:true,zoom:1.15})
  const now=Date.now()/1000,agents={}
  for(const [i,label,status,role,task]of (phone?[[0,'Pricing page','running','analyst','Compare pricing models for the launch.'],[1,'Signup flow','running','specialist','Fix the failing signup test.'],[2,'Checkout','running','reviewer','Review the checkout changes.'],[3,'Release notes','running','assistant','Draft the release notes.']]:[[0,'Research','running','analyst','Check the options for the next release.'],[1,'Audio tests','running','specialist','Investigate the intermittent audio test.'],[2,'Review','running','reviewer','Review the proposed changes.'],[3,'Notes','running','assistant','Draft the release notes.']]))agents[label]={label,status,role,model:'Claude Code',task,summary:task,question:'',spawned_at:now-90-i*20,updated_at:now,blocked_since:0,tool_uses:8+i,dirty_files:i,commits:0,base_branch:'main',tail:[],session_id:'',pid:0,seen_at:0}
  const lines=phone?[{kind:'you',text:'Fix the signup test, then draft the release notes.'},{kind:'claude',text:'I’ve split the work into four tasks. I’ll ask before anything ships.'}]:[{kind:'you',text:'Check the audio test and draft the release notes.'},{kind:'claude',text:'I’ve split the work into tasks. I’ll ask before publishing.'}]
  applyPatch('agents',{agents,scratchpad:{}},2)
  applyPatch('session',{...useSession.getState().data,model:'Claude Code',activity:'thinking',activity_detail:'Reviewing your work',duration_s:246,started_at:now-246},2)
  applyPatch('conversation',{lines,pending:[],speaking:{},partial:'',turn_active:true,turn_tools:[phone?'Running the signup test':'Checking the audio test'],turn_count:3},2)
  applyPatch('machine',{audio_choice:audio},2)
  useWiredStore.getState().setFromHello({session:2,conversation:2,agents:2,machine:2},['say','mic_mute','speaker_mute','pause','agent_send','set_audio_device','feedback_excerpt','feedback_submit'],['level'],{machine:'MacBook-Pro.local'})
 },[theme,phone,AUDIO])
 await page.waitForTimeout(1200)
 const file=path.join(out,'raw',`${name}-${width}.png`)
 await page.screenshot({path:file});await context.close();return file
}
for(const [name,theme] of THEMES){
 const files={1440:await shoot(name,theme,1440,DH),390:await shoot(name,theme,390,PH)}
 for(const w of [1440,390]){
  const data='data:image/png;base64,'+(await readFile(files[w])).toString('base64')
  const ctx=await browser.newContext({viewport:{width:w,height:w===1440?900:844}});const page=await ctx.newPage()
  await page.goto(SITE+'/',{waitUntil:'networkidle'})
  await page.evaluate(([src,w,h])=>{const f=document.querySelector('[data-product-film]');f.querySelector('video')?.remove();f.querySelector('picture').replaceWith(Object.assign(document.createElement('img'),{src,style:'display:block;width:100%;height:100%;object-fit:contain'}));f.querySelector('.film-window').style.aspectRatio=`${w}/${h}`},[data,w,w===1440?DH:PH])
  await page.waitForFunction(()=>[...document.images].every(i=>i.complete))
  await page.evaluate(()=>{const f=document.querySelector('[data-product-film]');const r=f.getBoundingClientRect();scrollTo(0,scrollY+r.top+r.height/2-innerHeight/2)})
  await page.waitForTimeout(1500)
  await page.screenshot({path:path.join(out,`fixed-${name}-${w}.png`)})
  await ctx.close()
 }
}
// side by side: 390 pair is laid out left/right; 1440 pair is stacked, since two 1440s do not fit a screen
for(const w of [1440,390]){
 const imgs=await Promise.all(THEMES.map(async([n])=>'data:image/png;base64,'+(await readFile(path.join(out,`fixed-${n}-${w}.png`))).toString('base64')))
 const ctx=await browser.newContext({viewport:{width:w===1440?1440:780,height:w===1440?1800:844}});const page=await ctx.newPage()
 await page.setContent(`<body style="margin:0;display:flex;flex-direction:${w===1440?'column':'row'};background:#fff">${imgs.map(s=>`<img src="${s}" style="display:block;width:${w}px">`).join('')}</body>`)
 await page.waitForFunction(()=>[...document.images].every(i=>i.complete))
 await page.screenshot({path:path.join(out,`fixed-compare-${w}.png`),fullPage:true})
 await ctx.close()
}
await browser.close()
