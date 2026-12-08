// One plain GET to a fixed static file on our own origin. The CDN access log
// records the request (path, os, time, referrer); that is the whole event. No
// cookie, no identifier, no body, nothing leaves the origin.
function countCopy(os:string) {
 try { fetch(`/m/install-copy.txt?os=${encodeURIComponent(os)}`,{cache:'no-store',credentials:'omit',keepalive:true}).catch(()=>{}) } catch {}
}

export function initDownload() {
 document.querySelectorAll<HTMLButtonElement>('[data-install-copy]').forEach(button=>{
  button.hidden=false
  button.addEventListener('click',async()=>{
   const panel=button.closest<HTMLElement>('.sub-panel')!,code=panel.querySelector('code')!,status=panel.querySelector('[role=status]')!
   countCopy(panel.dataset.os!)
   let message='Copied.'
   try { await navigator.clipboard.writeText(code.textContent!.trim()) }
   catch {
    const range=document.createRange();range.selectNodeContents(code)
    const selection=getSelection();selection?.removeAllRanges();selection?.addRange(range)
    code.focus({preventScroll:true});message='Selected. Copy with your keyboard.'
   }
   status.textContent=message
  })
 })
 // Start on the tab that matches this computer. Without script the first tab is shown.
 const platform=navigator.platform+' '+navigator.userAgent
 const pick=/Win/i.test(platform)?'os-windows':/Linux|X11/i.test(platform)&&!/Android/i.test(platform)?'os-linux':null
 if(pick)document.querySelector<HTMLInputElement>('#'+pick)!.checked=true
 if(/iPhone|iPad/.test(platform)||/Android/.test(platform)){
  document.querySelector<HTMLInputElement>('#top-mobile')!.checked=true
  if(/Android/.test(platform))document.querySelector<HTMLInputElement>('#mob-android')!.checked=true
 }
}
