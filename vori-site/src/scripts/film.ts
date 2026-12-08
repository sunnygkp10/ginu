export function initFilm(){
  const root=document.querySelector<HTMLElement>('[data-product-film]')!,video=root.querySelector('video')!,button=root.querySelector<HTMLButtonElement>('[data-film-pause]')!
  const reduced=matchMedia('(prefers-reduced-motion:reduce)'),phone=matchMedia('(max-width:600px)')
  let visible=false,paused=false,loaded=false
  const play=()=>{if(visible&&!paused&&!reduced.matches&&!document.hidden){if(!loaded){const av1=video.canPlayType('video/webm; codecs="av1"')!=='',d=root.dataset;video.src=(phone.matches?(av1?d.phoneFilm:d.phoneFilmMp4):(av1?d.desktopFilm:d.desktopFilmMp4))!;video.load();loaded=true}video.play().catch(()=>{})}else video.pause()}
  video.addEventListener('loadedmetadata',()=>{video.currentTime=Math.max(0,video.duration-7.3);play()})
  video.addEventListener('playing',()=>{root.toggleAttribute('data-playing',true)})
  video.addEventListener('ended',()=>{video.currentTime=Math.max(0,video.duration-7.3);play()})
  video.addEventListener('error',()=>{delete root.dataset.playing;button.hidden=true})
  const update=()=>{button.hidden=reduced.matches;button.setAttribute('aria-pressed',String(paused));button.setAttribute('aria-label',paused?'Play product video':'Pause product video');button.title=button.getAttribute('aria-label')!;if(reduced.matches)delete root.dataset.playing;play()}
  button.addEventListener('click',()=>{paused=!paused;update()});reduced.addEventListener('change',update);document.addEventListener('visibilitychange',play)
  phone.addEventListener('change',()=>{video.pause();delete root.dataset.playing;loaded=false;play()})
  new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;play()},{threshold:.1}).observe(root)
  update()
}
