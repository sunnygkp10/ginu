import { transitionContent } from './transition'
import { postEnquiry } from '../lib/form-request.mjs'

export function initForms() {
 const access=document.querySelector<HTMLElement>('#request-access')
 if(access)document.querySelectorAll<HTMLAnchorElement>('a[href="#request-access"]').forEach(link=>link.addEventListener('click',event=>{
  event.preventDefault()
  document.querySelector<HTMLElement>('#mobile-navigation:popover-open')?.hidePopover()
  history.replaceState(null,'','#request-access')
  access.querySelector<HTMLInputElement>('input:not([type=hidden])')?.focus({preventScroll:true})
  access.scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'instant':'smooth'})
 }))
 for(const form of document.querySelectorAll<HTMLFormElement>('[data-enquiry]')) {
  form.noValidate=true
  const fields=[...form.querySelectorAll<HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement>('input:not([type=hidden]),textarea,select')]
  const button=form.querySelector<HTMLButtonElement>('button[type=submit]')!,label=form.querySelector('[data-submit-label]')!,original=label.textContent
  const result=form.querySelector<HTMLElement>('.form-result')!,title=form.querySelector('[data-result-title]')!,copy=form.querySelector('[data-result-copy]')!
  let sending=false
  const validate=(field:HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement)=>{
   let error=''
   if(!field.value.trim())error=field.name==='email'?'Enter your email address.':field.tagName==='SELECT'?`Choose your ${field.name} platform.`:`Enter your ${field.name}.`
   else if(field.validity.typeMismatch)error='Use an email address like you@example.com.'
   else if(field.name==='message'&&field.value.trim().length<10)error='Add a little more detail (at least 10 characters).'
   else if(field.validity.tooLong)error='Please shorten this entry.'
   field.setAttribute('aria-invalid',String(!!error));field.setAttribute('aria-describedby',[`${field.id}-error`,field.name==='desktop'?'desktop-preference-note':''].filter(Boolean).join(' '))
   form.querySelector(`#${field.id}-error`)!.textContent=error
   return !error
  }
  fields.forEach(field=>field.addEventListener('input',()=>{if(field.getAttribute('aria-invalid')==='true')validate(field)}))
  form.addEventListener('submit',async event=>{
   event.preventDefault();if(sending||form.dataset.state==='success')return
   const invalid=fields.filter(field=>!validate(field));if(invalid.length){invalid[0].focus();return}
   form.style.setProperty('--submission-height',`${form.getBoundingClientRect().height}px`)
   sending=true;button.disabled=true;form.setAttribute('aria-busy','true');label.textContent='Sending…';form.dataset.state='sending'
   const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),Number(form.dataset.timeout))
   const payload=Object.fromEntries(new FormData(form));if(form.dataset.enquiry==='beta'||form.dataset.enquiry==='install')payload.consentVersion=form.dataset.consentVersion!
   // The install field names the OS tab the visitor is on, nothing more.
   if(form.dataset.enquiry==='install')payload.os=document.querySelector<HTMLInputElement>('input[name=dl-os]:checked')?.id.replace(/^os-/,'')??'unknown'
   try {
    await postEnquiry({endpoint:form.action,method:form.dataset.method,payload,signal:controller.signal})
    await transitionContent(form,()=>{
    form.dataset.state='success';title.textContent=form.dataset.enquiry==='install'?'Thanks, noted.':form.dataset.enquiry==='link'?'Check your email.':form.dataset.enquiry==='beta'?'Your request is in.':'Your message is with us.'
    copy.textContent=form.dataset.enquiry==='install'?'Now copy the command below.':form.dataset.enquiry==='link'?`We sent the link to ${payload.email}. Open it on your computer to install Ginu. It can take a minute to arrive.`:form.dataset.enquiry==='beta'?(payload.desktop==='mac'?`${form.dataset.timing} Your invitation will include the Mac build, setup steps and a direct way to get help.`:form.dataset.timing!):`Thanks for taking the time to write. ${form.dataset.timing} You do not need to send it again.`
    fields.forEach(field=>field.value='')
    })
   } catch {
    // The link and install forms show no support address, so their error copy cannot point to one.
    const kind=form.dataset.enquiry
    await transitionContent(form,()=>{form.dataset.state='error';title.textContent=kind==='install'?'That didn’t go through.':'We couldn’t confirm your request.';copy.textContent=kind==='install'?'Your address is still here; try again, or just copy the command below.':kind==='link'?'Your address is still here. Try again in a minute.':'Your details are still here. Try again, or email us using the address below and we’ll help you from there.'})
   } finally {clearTimeout(timer);sending=false;button.disabled=false;form.removeAttribute('aria-busy');label.textContent=original;result.focus({preventScroll:true});const box=result.getBoundingClientRect();if(box.top<100||box.bottom>innerHeight)result.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'instant':'smooth'})}
  })
 }
}
