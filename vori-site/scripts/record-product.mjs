// Raw recordings of the real dev app, in the app's Light theme (light-iris). Fixture data is isolated to each browser
// context; no live server, model, microphone or user vault is connected.
import {chromium} from 'playwright'
import {copyFile,readFile,writeFile} from 'node:fs/promises'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const APP=process.env.DEV_URL||'http://localhost:5173'
// The app must never reach a real server: only the dev server's own origin is allowed, sockets are refused.
// The one thing it serves itself is the example explainer page the scratchpad shows (scripts/lib/product-page.html).
const PAGE=await readFile(new URL('./lib/product-page.html',import.meta.url),'utf8')
const sealed=async ctx=>{await ctx.route('**/*',r=>{const u=new URL(r.request().url());if(u.pathname.startsWith('/page/'))return r.fulfill({status:200,contentType:'text/html',body:PAGE});return u.origin===new URL(APP).origin&&!/^\/(ws|audio|attach|lease-check|scratch-img)/.test(u.pathname)?r.continue():r.abort()})}
// Mock audio devices so the voice strip's device picker renders as in the real app.
const dev=(id,name,transport,is_default)=>({id,name,transport,is_default,available:true})
const AUDIO={supported:true,why:'',inputs:[dev('mic-builtin','Built-in microphone','built-in',true),dev('mic-airpods','AirPods Pro','bluetooth',false)],
 outputs:[dev('out-builtin','Built-in speakers','built-in',true),dev('out-airpods','AirPods Pro','bluetooth',false)],
 selected:{input:null,output:null},in_use:{input:'mic-builtin',output:'out-builtin'},fallback:{},switching:false,blocked:null,audio_home:'local'}
const root=fileURLToPath(new URL('../',import.meta.url))
const browser=await chromium.launch({headless:true})
// ONLY=phone re-records one frame and leaves the other's report entry alone.
const only=process.env.ONLY
const report=JSON.parse(await readFile(path.join(root,'review/rework/product-recording.json'),'utf8'))
try{for(const [name,width,height] of [['desktop',1440,Number(process.env.DESKTOP_H||800)],['phone',390,600]]){
 if(only&&only!==name)continue
 const context=await browser.newContext({viewport:{width,height},recordVideo:{dir:'/private/tmp/ginu-product-recording',size:{width,height}},reducedMotion:'no-preference',colorScheme:'light'})
 await sealed(context)
 const page=await context.newPage()
 // The orbit reserves room for each node's tag but not for the 132px card beside it, so at the default split the
 // blocked card on the right overhangs the 1440 frame. A narrower conversation pane gives the orbit the room.
 if(name==='desktop')await page.addInitScript(()=>localStorage.setItem('vori.split.home','420'))
 await page.goto(APP+'/?fixture=voice-thinking',{waitUntil:'networkidle'})
 await page.evaluate(async([phone,audio,zoomDesktop])=>{
  const {applyPatch,useSession}=await import('/src/store/slices.ts')
  const {useWiredStore}=await import('/src/store/wired.ts')
  const {useView}=await import('/src/store/view.ts')
  useView.getState().set({livingMark:'orbital',theme:'light-iris',frameGradient:false,zoom:phone?1.15:Number(zoomDesktop)})
  const now=Date.now()/1000,agents={}
  for(const [i,label,status,role,task]of (phone?[[0,'Pricing page','running','analyst','Compare pricing models for the launch.'],[1,'Signup flow','running','specialist','Fix the failing signup test.'],[2,'Checkout','running','reviewer','Review the checkout changes.'],[3,'Release notes','running','assistant','Draft the release notes.']]:[[0,'Research','running','analyst','Check the options for the next release.'],[1,'Audio tests','running','specialist','Investigate the intermittent audio test.'],[2,'Review','running','reviewer','Review the proposed changes.'],[3,'Notes','running','assistant','Draft the release notes.'],[4,'Docs','running','assistant','Update the setup guide.']])){const waiting=phone&&label==='Checkout';agents[label]={label,status:waiting?'blocked':status,role,model:'Claude Code',task,summary:task,question:waiting?'The checkout changes are ready. Would you like to review them?':'',spawned_at:now-90-i*20,updated_at:now,blocked_since:waiting?now-30:0,tool_uses:8+i,dirty_files:i,commits:0,base_branch:'main',tail:[],session_id:'',pid:0,seen_at:0}}
  const lines=phone?[{kind:'you',text:'Fix the signup test, then draft the release notes.'},{kind:'claude',text:'I’ve split the work into four tasks. I’ll ask before anything ships.'}]:[{kind:'you',text:'Check the audio test and draft the release notes.'},{kind:'claude',text:'I’ve split the work into tasks. I’ll ask before publishing.'}]
  // Realistic machine readings: a gentle deterministic walk, fed from before the first frame so the sparklines have history.
  {let n=10,k=0;const tick=()=>{k++;const cpu=38+7*Math.sin(k/3.1)+3*Math.sin(k*1.7),mem=65+2.5*Math.sin(k/9)+1*Math.sin(k*2.3),gpu=22+9*Math.sin(k/4.3)+3*Math.sin(k*1.3);applyPatch('session',{...useSession.getState().data,cpu_pct:cpu,mem_pct:mem,gpu_pct:gpu},++n)};for(let i=0;i<24;i++)setTimeout(tick,i*30);setInterval(tick,300)}
  // The phone's Live badge counts what needs you, and shows a placeholder dot until the permissions and attention slices have arrived; deliver them (empty) so it reads the blocked task.
  applyPatch('permissions',{pending:[]},2);applyPatch('attention',{pending_consent:{}},2)
  applyPatch('agents',{agents,scratchpad:{}},2)
  applyPatch('session',{...useSession.getState().data,model:'opus',activity:'thinking',activity_detail:'Reviewing your work',duration_s:246,started_at:now-246},2)
  applyPatch('conversation',{lines,pending:[],speaking:{},partial:'',turn_active:true,turn_tools:[phone?'Running the signup test':'Checking the audio test'],turn_count:3},2)
  applyPatch('machine',{audio_choice:audio},2)
  useWiredStore.getState().setFromHello({session:2,conversation:2,agents:2,machine:2},['say','mic_mute','speaker_mute','pause','agent_send','set_audio_device','feedback_excerpt','feedback_submit'],['level'],{machine:'example-mac'})
  if(!phone)setTimeout(()=>{applyPatch('agents',{agents:{...agents},scratchpad:{kind:'component',component:{type:'page',page:'p-0a1b2c3d',version:1,title:'Why the audio test fails',text:'Why the audio test fails one run in five'},opened_at:Date.now()/1000}},4);lines.push({kind:'claude',text:'It races the microphone. I put the explanation on the scratchpad.'});applyPatch('conversation',{lines:[...lines],pending:[],speaking:{},partial:'',turn_active:false,turn_tools:[],turn_count:5},4)},4200)
  setTimeout(()=>{const key=phone?'Checkout':'Review';agents[key]={...agents[key],status:'blocked',question:'The checkout changes are ready. Would you like to review them?',blocked_since:Date.now()/1000};applyPatch('agents',{agents:{...agents},scratchpad:{}},3);lines.push({kind:'claude',text:'The changes are ready for your review. The other tasks are still running.'});applyPatch('conversation',{lines:[...lines],pending:[],speaking:{},partial:'',turn_active:false,turn_tools:[],turn_count:4},3)},2800)
 },[name==='phone',AUDIO,process.env.DESKTOP_ZOOM||'1'])
 await page.waitForTimeout(800)
 // Refuse rather than record if the header is not showing the Ginu lockup (face, GINU, BETA).
 const lockup=await page.evaluate(()=>['[data-ginu-face]','[data-ginu-name]','[data-ginu-beta]'].map(s=>[...document.querySelectorAll(s)].some(e=>e.getBoundingClientRect().width>0&&getComputedStyle(e).visibility!=='hidden')))
 if(lockup.includes(false))throw new Error(`The ${name} header is not rendering the Ginu lockup; refusing to record.`)
 if(await page.evaluate(()=>document.documentElement.getAttribute('data-theme'))!=='light-iris')throw new Error('The app is not in the Light theme; refusing to record.')
 await page.screenshot({path:path.join(root,`src/assets/video/product-${name}.png`)})
 await page.waitForTimeout(6600)
 const video=page.video();await context.close()
 await copyFile(await video.path(),path.join(root,`src/assets/video/product-${name}.webm`))
 {const i=report.findIndex(r=>r.name===name),e={name,width,height,source:'vori-web dev server, isolated voice-thinking fixture plus four demonstration tasks',audio:false};i<0?report.push(e):report[i]=e}
 console.log(name)
}}finally{await browser.close()}
await writeFile(path.join(root,'review/rework/product-recording.json'),JSON.stringify(report,null,2)+'\n')
