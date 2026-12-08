/** Visual hierarchy review, with isolated browser data and no backend writes.
 * node scripts/verify-hierarchy.mjs before|after [origin] [output]
 * Both captures use the same notes, profile and 518-session history. */
import {chromium} from 'playwright';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const phase=process.argv[2]||'after';
const origin=process.argv[3]||'http://127.0.0.1:5190';
const out=process.argv[4]||`/tmp/vori-hierarchy-${phase}`;
await mkdir(out,{recursive:true});
const browser=await chromium.launch();
const page=await browser.newPage({viewport:{width:1440,height:900},reducedMotion:'reduce'});
const errors=[];
page.on('pageerror',e=>errors.push(e.message));
await page.routeWebSocket('**/*',ws=>ws.onMessage(()=>{}));
await page.route(/\/(api\/|lease-check|attach)/,route=>route.abort());
async function seed(){
 await page.evaluate(async()=>{
  const {useProfile,useMemoryMeta,useProjects,useShells}=await import('/src/store/slices.ts');
  const {useWiredStore}=await import('/src/store/wired.ts');
  const {useLive}=await import('/src/store/live.ts');
  const {useView}=await import('/src/store/view.ts');
  const {connection}=await import('/src/connection/connection.ts');
  const {queryClient}=await import('/src/connection/query.ts');
  useView.getState().set({theme:'dark-iris',zoom:1});
  const now=Date.now();
  const notes=[
   ['about-me','Give me the recommendation and explain the trade-off.','Start with a clear recommendation, then explain what it costs and why it fits. I would rather discuss one considered choice than choose from an unranked list.'],
   ['conventions','Keep project decisions alongside the work they describe.','Write down a decision with its reasons while the context is still fresh. Keep the note with the project so the next conversation starts with the same understanding.'],
   ['conventions','Changes should include the checks that prove they work.','A finished change includes a focused test and a real build. For visual changes, compare the rendered result rather than relying on the source alone.'],
   ['decisions','The current project uses a small set of shared components.','Reuse the existing components for navigation, fields and feedback. Their behavior is part of the product, and should stay consistent as new screens are added.'],
   ['decisions','Keep an explicit record of what is intentionally deferred.','A deferred decision is not a forgotten task. Record the reason and the condition that would make it worth revisiting.'],
   ['projects/reading-room','The reading room keeps working notes close to each draft.','The current focus is the first useful reading view. Drafts and their supporting notes belong together, without forcing the reader to open several panels.'],
  ].map(([scope,title,body],i)=>({id:`review-note-${i}`,scope,title,body,path:`${scope}/review-${i}.md`,status:'active',note_kind:'fact',tags:[],created:new Date(now-(i+3)*86400000).toISOString(),last_confirmed:new Date(now-i*86400000).toISOString(),confirmations:3-i%3}));
  window.hierarchyNotes=notes;
  const detail=id=>{const n=window.hierarchyNotes.find(n=>n.id===id);if(!n)throw Error('Note missing');return {path:n.path,body:n.body,frontmatter:{...n,kind:n.note_kind},content_hash:'review',history:[{commit:'review',at:n.last_confirmed,actor:'you',reason:'Confirmed in conversation'}]}};
  connection.act=()=>{};connection.command=()=>{};
  connection.query=async(name,params={})=>{
   if(name==='memory.tree')return {entries:window.hierarchyNotes};
   if(name==='memory.note')return detail(params.id);
   if(name==='memory.note.history')return {chain:[window.hierarchyNotes.find(n=>n.id===params.id)].filter(Boolean)};
   if(name==='memory.search')return {hits:window.hierarchyNotes.filter(n=>n.title.toLowerCase().includes(params.text.toLowerCase()))};
   if(name==='memory.sessions')return {sessions:[]};
   return {};
  };
  queryClient.setQueryData(['memory.tree',{}],{entries:notes});
  notes.forEach(n=>{queryClient.setQueryData(['memory.note',{id:n.id}],detail(n.id));queryClient.setQueryData(['memory.note.history',{id:n.id}],{chain:[n]});});
  useMemoryMeta.getState().apply({...useMemoryMeta.getState().data,dreamer:{status:'idle',scheduled:[],recent:[]}},-1);
  useProfile.getState().apply({fields:[{key:'name',value:'Alex Morgan',learned:'conversation'},{key:'call_me',value:'Alex',learned:'conversation'},{key:'role',value:'Independent developer',learned:'conversation'},{key:'current_work',value:'A reading room for working notes',learned:'conversation'},{key:'timezone',value:'Europe/London',learned:'conversation'},{key:'location',value:'Valencia',learned:'conversation'}],usage:Array.from({length:518},(_,i)=>({session:`review-session-${i}`,started_ms:now-i*3600000,ended_ms:now-i*3600000+(12+i%43)*60000,turns:2+i%12}))},-1);
  const learned={total:0,decisions:0,conventions:0};
  const project={slug:'reading-room',name:'Reading room',product:'',problem:'Keep notes near each draft',status:'active',stage:'design',stage_label:'design stage',updated_at:1,learned,stages:Object.fromEntries(['research','requirements','design','tasks'].map(stage=>[stage,{exists:true,state:'drafted',fact:'',updated_at:1}])),tasks:{done:0,open:0,board_open:0,rows:[]}};
  useProjects.getState().apply({products:[],projects:[project],active:''},1);
  useShells.getState().apply({shells:[{id:'review-shell',name:'Workspace',group:'',cwd:'/review',cmd:'zsh',status:'dead',attached_by:[],activity_at:0,last_input_at:0,cols:80,rows:24,sort_key:0}],groups:[],tmux:{present:true,version:'review',hint:''}},-1);
  useWiredStore.setState({ready:true,slices:new Set(['profile','memory_meta','projects','shells']),acts:new Set(['profile_set','profile_delete','memory.forget','dreamer.run']),queries:new Set(['memory.tree','memory.note','memory.note.history','memory.search','memory.sessions'])});
  useLive.getState().setConn('live');
 });
 await page.evaluate(()=>document.fonts.ready);
 await page.getByText('warming up',{exact:true}).waitFor({state:'hidden'});
 await page.locator('main').waitFor({state:'visible'});
 await page.waitForTimeout(300);
}
async function go(route){await page.goto(origin+route);await seed();}
try{
 await go('/memory');
 await page.getByRole('tab',{name:'Notes',exact:true}).click();
 await page.screenshot({path:`${out}/memory.png`});
 await page.getByRole('button',{name:/The current project uses/}).click();
 await page.waitForTimeout(250);
 await page.screenshot({path:`${out}/memory-selected.png`});
 await go('/settings/profile');
 await page.screenshot({path:`${out}/profile.png`});
 await page.getByRole('heading',{name:'Usage',exact:true}).scrollIntoViewIfNeeded();
 await page.screenshot({path:`${out}/profile-usage.png`});
 await page.getByRole('heading',{name:'Sessions',exact:true}).scrollIntoViewIfNeeded();
 await page.screenshot({path:`${out}/profile-sessions.png`});
 const metrics={phase,errors,themes:[],navigation:[]};
 if(phase==='after'){
  const luminance=hex=>{const channels=hex.slice(1).match(/../g).map(v=>parseInt(v,16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);return channels[0]*.2126+channels[1]*.7152+channels[2]*.0722;};
  const contrast=(a,b)=>(Math.max(luminance(a),luminance(b))+.05)/(Math.min(luminance(a),luminance(b))+.05);
  for(const theme of ['dark-iris','light-sky','light-iris','dark-teal','dark-sky','dark-ember']){
   for(const route of ['/memory','/settings/profile']){
    await go(route);await page.evaluate(async theme=>{const {useView}=await import('/src/store/view.ts');useView.getState().set({theme});},theme);await page.waitForTimeout(250);
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.theme),theme);
    const tokens=await page.evaluate(()=>{const s=getComputedStyle(document.documentElement);return Object.fromEntries(['bg','bg-raised','bg-sunken','line','edge','control-edge','fg','fg-muted','accent'].map(t=>[t,s.getPropertyValue('--'+t).trim()]));});
    assert.ok(contrast(tokens.bg,tokens['bg-raised'])>=1.3,theme+' elevation');
    assert.ok(contrast(tokens.fg,tokens['bg-raised'])>=4.5,theme+' raised foreground');
    assert.ok(contrast(tokens['fg-muted'],tokens['bg-raised'])>=4.5,theme+' raised prose');
    assert.ok(luminance(tokens['bg-sunken'])<luminance(tokens.bg),theme+' inset depth');
    if(route==='/memory'){
     metrics.themes.push({theme,...tokens,raisedContrast:contrast(tokens.bg,tokens['bg-raised']),borderContrast:contrast(tokens.bg,tokens.border)});
     assert.equal(await page.locator('.memory-preview-body').count(),3);
     assert.match(await page.locator('.memory-preview-body').first().innerText(),/clear recommendation/);
     assert.equal(await page.locator('.memory-note-row').count(),6);
     assert.equal(await page.locator('.memory-scope').evaluateAll(es=>es.every(e=>e.scrollHeight<=e.clientHeight+2)),true,'Scope groups must not clip their rows');
     await page.getByRole('button',{name:/The current project uses/}).click();await page.waitForTimeout(250);
     const selected=await page.locator('.memory-note-row[aria-current=true]').evaluate(e=>({border:getComputedStyle(e).borderLeftColor,background:getComputedStyle(e).backgroundColor}));
     const accent=await page.evaluate(()=>{const e=document.createElement('i');e.style.color='var(--accent)';document.body.append(e);const c=getComputedStyle(e).color;e.remove();return c;});
     assert.equal(selected.border,accent);assert.notEqual(selected.background,'rgba(0, 0, 0, 0)');
    }else{
     const blocks=await page.locator('.profile-usage-summary,.profile-usage-equivalent,.profile-sessions').evaluateAll(es=>es.map(e=>({bg:getComputedStyle(e).backgroundColor,border:getComputedStyle(e).borderTopWidth,box:e.getBoundingClientRect().toJSON()})));
     assert.equal(blocks.length,3);assert.ok(blocks.every(b=>b.border==='1px'));
     assert.ok(blocks[1].box.y>=blocks[0].box.bottom+20&&blocks[2].box.y>=blocks[1].box.bottom+20);
     assert.equal(await page.locator('.profile-session-table [role=row]').count(),11);
     await page.getByRole('button',{name:'Older',exact:true}).click();assert.match(await page.locator('.profile-paging-count').innerText(),/11–20 of 518/);
     await page.getByRole('button',{name:'Newer',exact:true}).click();
     await page.getByRole('heading',{name:'Usage',exact:true}).scrollIntoViewIfNeeded();
     const height=await page.locator('.profile-screen').evaluate(e=>e.scrollHeight);assert.ok(height<4000,`Profile height ${height}`);
    }
    await page.screenshot({path:`${out}/${theme}-${route.includes('memory')?'memory-selected':'profile-usage'}.png`});
   }
  }
  for(const route of ['/settings/profile','/work/projects','/extensions/agents','/about/Ginu','/shell']){
   await go(route);
   const type=await page.locator('.secondary-nav-label,.secondary-nav-description').evaluateAll(es=>es.filter(e=>e.getClientRects().length).map(e=>({role:e.classList.contains('secondary-nav-label')?'item':'description',size:getComputedStyle(e).fontSize,face:getComputedStyle(e).fontFamily})));
   assert.ok(type.length,route+' has secondary navigation');
   assert.ok(type.every(t=>t.size==='13px'&&t.face.startsWith('Lexend')),route+' unified navigation roles');
   metrics.navigation.push({route,type});await page.screenshot({path:`${out}/nav-${route.split('/')[1]}.png`});
  }
  for(const width of [390,768,1024,1440]){
   await page.setViewportSize({width,height:900});await go('/settings/profile');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
   assert.equal(await page.locator('.profile-screen').evaluate(e=>e.scrollWidth<=e.clientWidth),true);
   if(width===390){await page.evaluate(async()=>{const {useView}=await import('/src/store/view.ts');useView.getState().set({zoom:1.5});});await page.waitForTimeout(250);assert.equal(await page.locator('.profile-screen').evaluate(e=>e.scrollWidth<=e.clientWidth),true);await page.screenshot({path:`${out}/profile-mobile-large.png`});}
   await go('/memory');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width);
   // Memory is intentionally desktop-only in the route manifest. Preserve
   // its phone guard rather than bypassing it just to photograph a layout.
   if(width<768){assert.equal(await page.locator('.memory-screen').count(),0);continue;}
   assert.equal(await page.locator('.memory-screen').evaluate(e=>e.scrollWidth<=e.clientWidth),true);
   await page.getByRole('button',{name:'Read note and history'}).first().click();await page.waitForTimeout(250);
   assert.equal(await page.locator('.memory-screen').evaluate(e=>e.scrollWidth<=e.clientWidth),true);
   const back=page.getByRole('button',{name:'back to recent notes'});
   await page.keyboard.press('Tab');
   await back.focus();
   const focus=await back.evaluate(e=>({visible:e.matches(':focus-visible'),width:getComputedStyle(e).outlineWidth,color:getComputedStyle(e).outlineColor,accent:getComputedStyle(e).color}));
   assert.equal(focus.visible,true);assert.equal(focus.width,'2px');assert.equal(focus.color,focus.accent);
   await back.click();await page.getByRole('heading',{name:'Recently confirmed'}).waitFor({state:'visible'});
  }
  // Browser-rendered side-by-side comparisons; sources remain 1440×900.
  const compare=await browser.newPage({viewport:{width:2880,height:940}});
  for(const name of ['memory','memory-selected','profile','profile-usage']){
   const before=(await readFile(`/tmp/vori-hierarchy-before/${name}.png`)).toString('base64');
   const after=(await readFile(`${out}/${name}.png`)).toString('base64');
   await compare.setContent(`<body style="margin:0"><div style="display:flex">${[before,after].map((src,i)=>`<section style="width:1440px"><p style="height:40px;margin:0;display:grid;place-items:center;font:18px system-ui">${i?'After':'Before'}</p><img width="1440" height="900" src="data:image/png;base64,${src}"></section>`).join('')}</div></body>`);
   await compare.screenshot({path:`${out}/${name}-comparison.png`});
  }
  await compare.close();
 }
 assert.deepEqual(errors,[]);
 await writeFile(`${out}/verification.json`,JSON.stringify(metrics,null,2));
 console.log(`Captured ${phase}: ${out}`);
}finally{await browser.close();}
