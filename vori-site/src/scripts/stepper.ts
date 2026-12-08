// Button-driven section stepping. Each activation moves to the next stop below
// the current viewport top, or back to the top from the last one, and puts
// focus on the section it landed on. Free scrolling is never intercepted.
export function initStepper() {
  const button = document.querySelector<HTMLButtonElement>('[data-section-stepper]')
  if (!button) return
  const explicit = [...document.querySelectorAll<HTMLElement>('[data-step-section]')]
  const stops = explicit.length ? explicit : [...document.querySelectorAll<HTMLElement>('main > :is(section, [data-home-section])')]
  const footer = document.querySelector<HTMLElement>('[data-site-footer]')
  if (footer) stops.push(footer)
  if (stops.length < 2) return
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const header = () => parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--header-height')) || 0
  stops.forEach(stop => { if (!stop.hasAttribute('tabindex')) stop.tabIndex = -1; stop.setAttribute('data-step-target', '') })

  const top = (stop: HTMLElement) => {
    const margin = parseFloat(getComputedStyle(stop).scrollMarginTop) || header()
    return Math.round(stop.getBoundingClientRect().top + scrollY - margin)
  }
  const next = () => {
    const here = Math.round(scrollY)
    const atEnd = here + innerHeight >= document.documentElement.scrollHeight - 2
    if (atEnd) return null
    return stops.find(stop => top(stop) > here + 8) ?? null
  }
  const name = (stop: HTMLElement) => {
    if (stop.matches('footer')) return 'Footer'
    const heading = stop.getAttribute('aria-label') || stop.querySelector('h1, h2')?.textContent || ''
    return heading.replace(/\s+/g, ' ').trim() || 'below'
  }
  const update = () => {
    const target = next()
    button.dataset.direction = target ? 'down' : 'up'
    button.setAttribute('aria-label', target ? `Next section: ${name(target)}` : 'Back to top')
    button.title = button.getAttribute('aria-label')!
  }
  let settle = 0
  const go = (stop: HTMLElement | null) => {
    const y = stop ? top(stop) : 0
    const land = () => {
      clearTimeout(settle)
      removeEventListener('scrollend', land)
      if (stop) stop.focus({ preventScroll: true })
      else { const main = document.querySelector<HTMLElement>('#content'); if (main) { main.tabIndex = -1; main.focus({ preventScroll: true }) } }
      update()
    }
    if (reduced.matches) { scrollTo({ top: y, behavior: 'instant' }); land(); return }
    if ('onscrollend' in window) addEventListener('scrollend', land, { once: true })
    settle = window.setTimeout(land, 900)
    scrollTo({ top: y, behavior: 'smooth' })
  }
  button.addEventListener('click', () => go(next()))
  let frame = 0
  addEventListener('scroll', () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; update() }) }, { passive: true })
  button.hidden = false
  update()
}
