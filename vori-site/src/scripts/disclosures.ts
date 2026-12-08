import { durationToken } from '../lib/duration.mjs'

/** Keep the summary anchored while the document flows to its new height.
 * Native details remains the no-JS and reduced-motion fallback. */
export function initDisclosures() {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  document.querySelectorAll('details').forEach(details => {
    const summary = details.querySelector('summary')
    if (!summary) return
    let animation: Animation | undefined
    let expanded = details.open
    const settle = () => {
      animation?.cancel()
      animation = undefined
      details.open = expanded
      details.style.removeProperty('overflow')
    }
    summary.addEventListener('click', event => {
      if (reduced.matches) return
      event.preventDefault()
      const start = details.getBoundingClientRect().height
      animation?.cancel()
      expanded = !expanded
      details.open = true
      const style = getComputedStyle(details)
      const end = expanded ? details.getBoundingClientRect().height
        : summary.getBoundingClientRect().height + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom) + parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth)
      details.style.overflow = 'clip'
      animation = details.animate([{ height: `${start}px` }, { height: `${end}px` }], {
        duration: durationToken(style, '--dur-arrival', 640),
        easing: style.getPropertyValue('--ease-out').trim(),
      })
      animation.onfinish = settle
    })
    details.addEventListener('toggle', () => { if (!animation) expanded = details.open })
    reduced.addEventListener('change', () => { if (reduced.matches) settle() })
  })
}
