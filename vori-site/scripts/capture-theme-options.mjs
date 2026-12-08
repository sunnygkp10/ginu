// Theme comparison for the product poster: renders the app (mock data only, vori-web dev server in
// ?fixture=voice-thinking mode, no live backend) in each candidate theme at the poster sizes, then drops
// each render into the home page's film section at 1440 and 390 for an in-context comparison.
//   node scripts/capture-theme-options.mjs [outdir]
// Needs vori-web dev on APP_URL (default :5391) and the site dev server on SITE_URL (default :4391).
import {chromium} from 'playwright'
import {mkdir,readFile} from 'node:fs/promises'
import path from 'node:path'
const out=path.resolve(process.argv[2]||'/tmp/sitethemeshots'),APP=process.env.APP_URL||'http://localhost:5391',SITE=process.env.SITE_URL||'http://localhost:4391'
const THEMES=[['material-red','material-red-dark'],['material-pink','material-pink-dark'],['tangerine','tangerine-dark']]
await mkdir(path.join(out,'raw'),{recursive:true})
const browser=await chromium.launch()
// The app must never reach a real server: only the dev server's own origin is allowed, sockets are refused.
const sealed=async ctx=>{await ctx.route('**/*',r=>{const u=new URL(r.request().url());return u.origin===new URL(APP).origin&&!/^\/(ws|audio|attach|lease-check|scratch-img)/.test(u.pathname)?r.continue():r.abort()})}
async function shoot(theme,name,width,height){
 const phone=width<600
 const context=await browser.newContext({viewport:{width,height},colorScheme:'dark',reducedMotion:'no-preference'});await sealed(context)
 const page=await context.newPage()
 await page.goto(APP+'/?fixture=voice-thinking',{waitUntil:'networkidle'})
 await page.evaluate(async([theme,phone])=>{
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
  useWiredStore.getState().setFromHello({session:2,conversation:2,agents:2},['say','mic_mute','speaker_mute','pause','agent_send'],['level'])
 },[theme,phone])
 await page.waitForTimeout(1200)
 const file=path.join(out,'raw',`${name}-${width}.png`)
 await page.screenshot({path:file});await context.close();return file
}
for(const [theme,name] of THEMES){
 const files={1440:await shoot(theme,name,1440,580),390:await shoot(theme,name,390,600)}
 for(const w of [1440,390]){
  const data='data:image/png;base64,'+(await readFile(files[w])).toString('base64')
  const ctx=await browser.newContext({viewport:{width:w,height:w===1440?900:844}});const page=await ctx.newPage()
  await page.goto(SITE+'/',{waitUntil:'networkidle'})
  await page.evaluate(src=>{const f=document.querySelector('[data-product-film]');f.querySelector('video')?.remove();f.querySelector('picture').replaceWith(Object.assign(document.createElement('img'),{src,style:'display:block;width:100%;height:100%;object-fit:contain'}))},data)
  await page.waitForFunction(()=>[...document.images].every(i=>i.complete))
  await page.evaluate(()=>{const f=document.querySelector('[data-product-film]');const r=f.getBoundingClientRect();scrollTo(0,scrollY+r.top+r.height/2-innerHeight/2)})
  await page.waitForTimeout(1500)
  await page.screenshot({path:path.join(out,`${name}-${w}.png`)})
  await ctx.close()
 }
}
await browser.close()
