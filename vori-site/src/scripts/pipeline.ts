export function initPipeline() {
  const root=document.querySelector<HTMLElement>('[data-pipeline]')
  if(!root)return
  const steps=[...root.querySelectorAll<HTMLElement>('[data-journey-stage]')],planes=[...root.querySelectorAll<HTMLElement>('[data-plane]')]
  // `.guide-reader` used to be this page's scroll container and everything here
  // was measured against it. Since 481aaaad the lesson scrolls natively — the
  // reader has `overflow-y: visible` and its scrollHeight equals its
  // clientHeight — so measuring from it left `data-progress` pinned at 0.00 at
  // every scroll position and the six planes frozen on stage one. The scene is
  // `position: sticky; top: 2rem`, so it is the stable viewport-relative
  // reference the reader used to be.
  const scene=root.querySelector<HTMLElement>('.journey-scene')!,button=root.querySelector<HTMLButtonElement>('[data-journey-pause]')!
  const enabled=matchMedia('(min-width:1050px) and (prefers-reduced-motion:no-preference)')
  let paused=false,frame=0,active=-1,visible=false
  const draw=()=>{
    frame=0
    if(!enabled.matches||paused||!visible||document.hidden)return
    const top=scene.getBoundingClientRect().top+80
    const bounds=steps.map(step=>step.getBoundingClientRect())
    const current=Math.max(0,bounds.findLastIndex(rect=>rect.top<=top))
    const progress=Math.max(0,Math.min(steps.length-1,current+(top-bounds[current].top)/bounds[current].height))
    root.dataset.progress=progress.toFixed(2)
    planes.forEach((plane,i)=>{const offset=i-progress;plane.style.transform=`translateY(${offset*63}px) translateZ(${-Math.abs(offset)*85}px) rotateX(${48+Math.min(1,Math.abs(offset))*12}deg) rotateZ(-15deg)`;plane.style.opacity=String(Math.max(0,1-Math.abs(offset)*.19));plane.style.zIndex=String(20-Math.round(Math.abs(offset)*2))})
    const next=Math.round(progress)
    if(next!==active){active=next;root.querySelector('[data-journey-count]')!.textContent=`${String(next+1).padStart(2,'0')} / 06`;root.querySelector('[data-journey-input]')!.textContent=['Sound','Live audio','Your spoken turn','Text + context','Agent response','Reply in words'][next];root.querySelector('[data-journey-output]')!.textContent=['Live audio','A spoken turn','Words on screen','A reply or action','Sentences to speak','Speech on your computer'][next]}
  }
  const queue=()=>{if(!frame)frame=requestAnimationFrame(draw)}
  const update=()=>{root.classList.toggle('journey-ready',enabled.matches);button.hidden=!enabled.matches;button.setAttribute('aria-pressed',String(paused));button.setAttribute('aria-label',paused?'Play pipeline motion':'Pause pipeline motion');button.title=button.getAttribute('aria-label')!;queue()}
  button.addEventListener('click',()=>{paused=!paused;update()})
  window.addEventListener('scroll',queue,{passive:true})
  window.addEventListener('resize',queue,{passive:true});enabled.addEventListener('change',update);document.addEventListener('visibilitychange',queue)
  new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;queue()},{rootMargin:'100px'}).observe(root)
  update()
}
