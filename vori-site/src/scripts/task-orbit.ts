// Running work, a result, then the one decision. Static HTML shows the final state.
export function initTaskOrbit() {
 const root=document.querySelector<HTMLElement>('[data-task-orbit]')!,reduced=matchMedia('(prefers-reduced-motion:reduce)')
 const tasks=[...root.querySelectorAll<HTMLElement>('[data-attention-task]')]
 const stages=[
  {states:['Exploring the options','Checking the fix','Checking the change','Writing a draft'],kinds:['running','running','running','running'],counts:[4,0,0],message:'Four tasks are moving. You have room to focus.'},
  {states:['Exploring the options','Checking the fix','Checking the change','Draft ready'],kinds:['running','running','running','done'],counts:[3,0,1],message:'The draft is ready. Review it when you reach a gap.'},
  {states:['Exploring the options','Checking the fix','Ready for your decision','Draft ready'],kinds:['running','running','attention','done'],counts:[2,1,1],message:'One decision needs you. The rest keeps moving.'},
 ]
 // No pause control; see VoicePulse.astro. Reduced motion jumps straight to
 // the final state, and the loop stops off screen and on a hidden tab.
 let visible=false,elapsed=0,last=0,frame=0,current=-1
 const show=(index:number)=>{
  if(index===current)return
  current=index;root.dataset.attentionStage=String(index)
  const stage=stages[index]
  tasks.forEach((task,i)=>{task.classList.remove('is-running','is-done','is-attention');task.classList.add(`is-${stage.kinds[i]}`);task.querySelector('[data-task-state]')!.textContent=stage.states[i]})
  ;['running','attention','ready'].forEach((name,i)=>{root.querySelector(`[data-count-${name}]`)!.textContent=String(stage.counts[i])})
  root.querySelector('[data-attention-message]')!.textContent=stage.message
 }
 const tick=(now:number)=>{
  if(last)elapsed=(elapsed+Math.min(now-last,100))%8400
  last=now;show(elapsed<1900?0:elapsed<3800?1:2);frame=requestAnimationFrame(tick)
 }
 const update=()=>{
  cancelAnimationFrame(frame);last=0
  const running=visible&&!reduced.matches&&!document.hidden
  root.dataset.orbitMotion=running?'running':'paused'
  if(reduced.matches)show(2)
  if(running)frame=requestAnimationFrame(tick)
 }
 reduced.addEventListener('change',update);document.addEventListener('visibilitychange',update)
 new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;update()},{threshold:.15}).observe(root)
 show(2);update()
}
