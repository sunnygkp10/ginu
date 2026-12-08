import {transitionContent} from './transition'

export function initReleases() {
 document.querySelectorAll<HTMLButtonElement>('[data-copy-checksum]').forEach(button=>{
  button.hidden=false
  button.addEventListener('click',async()=>{
   const box=button.closest<HTMLElement>('.release-checksum')!,code=box.querySelector('code')!,status=box.querySelector('[role=status]')!
   let message='Checksum copied.'
   try { await navigator.clipboard.writeText(code.textContent!.trim()) }
   catch {
    const range=document.createRange();range.selectNodeContents(code)
    const selection=getSelection();selection?.removeAllRanges();selection?.addRange(range)
    code.focus({preventScroll:true});message='Checksum selected. Copy with your keyboard.'
   }
   await transitionContent(box,()=>{status.textContent=message})
  })
 })
}
