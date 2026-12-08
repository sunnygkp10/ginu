export function initGuide() {
  const reduced=matchMedia('(prefers-reduced-motion:reduce)')
  document.querySelectorAll<HTMLElement>('[data-guide-diagram]').forEach(diagram=>{
    const button=diagram.querySelector<HTMLButtonElement>('[data-diagram-pause]')!
    let playing=true,visible=false
    const update=()=>{diagram.dataset.diagramMotion=playing&&visible&&!reduced.matches&&!document.hidden?'running':'paused';button.hidden=reduced.matches;button.setAttribute('aria-label',playing?'Pause diagram':'Play diagram');button.setAttribute('aria-pressed',String(!playing));button.title=button.getAttribute('aria-label')!}
    new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;update()},{threshold:.1}).observe(diagram)
    button.addEventListener('click',()=>{playing=!playing;update()});reduced.addEventListener('change',update);document.addEventListener('visibilitychange',update);update()
  })
  const search=document.querySelector<HTMLElement>('[data-guide-search]')
  if(search){
    const input=search.querySelector<HTMLInputElement>('input')!,cards=[...document.querySelectorAll<HTMLElement>('[data-search]')],status=search.querySelector('[data-search-status]')!
    search.hidden=false
    input.addEventListener('input',()=>{const words=input.value.trim().toLowerCase().split(/\s+/);let count=0;cards.forEach(card=>{card.hidden=!words.every(word=>card.dataset.search!.toLowerCase().includes(word));if(!card.hidden)count++});document.querySelectorAll<HTMLElement>('[data-guide-group]').forEach(group=>{group.hidden=!group.querySelector('[data-search]:not([hidden])')});status.textContent=input.value?`${count} ${count===1?'topic':'topics'} found.`:''})
  }
  const frame=document.querySelector<HTMLElement>('[data-tutorial]')
  if(!frame)return
  const reader=frame.querySelector<HTMLElement>('.guide-reader')!
  const sections=[...frame.querySelectorAll<HTMLElement>('[data-lesson-section]')]
  const sectionLinks=[...frame.querySelectorAll<HTMLAnchorElement>('[data-section-link]')]
  let readingFrame=0
  const updateReading=()=>{
    readingFrame=0
    const edge=(document.querySelector('[data-site-header]')?.getBoundingClientRect().height||76)+130
    const active=sections.filter(section=>section.getBoundingClientRect().top<=edge).at(-1)
    sectionLinks.forEach(link=>{if(active?.id===link.dataset.sectionLink)link.setAttribute('aria-current','location');else link.removeAttribute('aria-current')})
  }
  const scheduleReading=()=>{if(!readingFrame)readingFrame=requestAnimationFrame(updateReading)}
  window.addEventListener('scroll',scheduleReading,{passive:true})
  new ResizeObserver(scheduleReading).observe(reader)
  const goToSection=(id:string,smooth:boolean)=>{
    const target=document.getElementById(id)
    if(!target||!reader.contains(target))return
    target.classList.remove('reveal-pending')
    target.scrollIntoView({block:'start',behavior:smooth&&!reduced.matches?'smooth':'instant'})
  }
  sectionLinks.forEach(link=>link.addEventListener('click',event=>{event.preventDefault();history.replaceState(null,'',link.hash);goToSection(link.dataset.sectionLink!,true)}))
  if(location.hash)requestAnimationFrame(()=>{goToSection(decodeURIComponent(location.hash.slice(1)),false)})
  updateReading()
}
