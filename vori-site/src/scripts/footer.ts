// The footer's top edge rounds off as it rises into view and flattens again as
// it leaves. Scroll position drives one custom property; the CSS turns that
// into a border radius. Nothing here measures layout more than once per frame,
// and under reduced motion the edge simply stays at its resting curve.
export function initFooter() {
  const footer = document.querySelector<HTMLElement>('[data-site-footer]')
  if (!footer) return
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  let frame = 0
  const draw = () => {
    frame = 0
    if (reduced.matches) { footer.style.removeProperty('--footer-curve'); return }
    const top = footer.getBoundingClientRect().top
    // 0 while the footer is below the fold; 1 once its top edge has risen a
    // third of the viewport. Scrolling back down runs the same curve in reverse.
    const progress = Math.min(1, Math.max(0, (innerHeight - top) / (innerHeight * 0.35)))
    const eased = 1 - Math.pow(1 - progress, 3)
    footer.style.setProperty('--footer-curve', eased.toFixed(3))
  }
  const queue = () => { if (!frame) frame = requestAnimationFrame(draw) }
  addEventListener('scroll', queue, { passive: true })
  addEventListener('resize', queue, { passive: true })
  reduced.addEventListener('change', queue)
  footer.classList.add('footer-curves')
  queue()
}
