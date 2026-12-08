import { durationToken } from '../lib/duration.mjs'

/**
 * Below this, a rotation is not a carousel, it is a strobe. The dwell comes
 * from --loop-showcase; the floor is here so that a token this script cannot
 * make sense of degrades to slow rather than to a flashing panel.
 */
const MINIMUM_DWELL = 1200

/**
 * The visibility gate needs two thresholds, not one. A section sitting at
 * 30-50% visible — scrolled halfway into frame and left there — parks right
 * on top of a single 0.35 cutoff, and ordinary sub-pixel noise (another
 * animation on the page reflowing, a scroll settling) crosses it back and
 * forth for as long as the reader stays put. Every crossing used to call
 * schedule(), which unconditionally reset the auto-advance timer, so the
 * carousel either froze mid-cycle or advanced at whatever uneven interval
 * the noise happened to allow. A gap between an enter and an exit threshold
 * means jitter around either edge lands inside the dead zone and changes
 * nothing.
 */
const VISIBLE_ENTER = .35
const VISIBLE_EXIT = .15

/** One carousel per section, however many times the module is asked to start. */
const running = new WeakSet<HTMLElement>()

export function initShowcase() {
  const root = document.querySelector<HTMLElement>('[data-showcase]')
  if (!root || running.has(root)) return
  running.add(root)
  const choices = [...root.querySelectorAll<HTMLAnchorElement>('[data-choice]')]
  const proofs = [...root.querySelectorAll<HTMLElement>('[data-proof]')]
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const delay = Math.max(MINIMUM_DWELL, durationToken(getComputedStyle(root), '--loop-showcase', 2000))
  let selected = -1, timer: ReturnType<typeof setTimeout> | undefined
  let visible = false, hovered = false, focused = false, manual = false
  const schedule = () => {
    clearTimeout(timer)
    root.toggleAttribute('data-auto', visible && !hovered && !focused && !manual && !reduced.matches && !document.hidden)
    if (!root.hasAttribute('data-auto')) return
    timer = setTimeout(() => { select(selected + 1); schedule() }, delay)
  }
  /**
   * The one place the active panel is decided. Everything else — the timer, a
   * click, the keyboard, the hash — asks for an index and this settles it, so
   * two of them can never each believe they are in charge. Landing on the panel
   * that is already up is not a transition and must not restart the crossfade:
   * that is what turns a scheduling mistake into a flicker instead of a pause.
   */
  const select = (index: number, focus = false) => {
    const next = (index + choices.length) % choices.length
    if (next === selected) {
      if (focus) choices[next].focus({ preventScroll: true })
      return
    }
    selected = next
    choices.forEach((choice, i) => {
      choice.setAttribute('aria-selected', String(i === selected))
      choice.tabIndex = i === selected ? 0 : -1
      proofs[i].hidden = i !== selected
      proofs[i].inert = i !== selected
      proofs[i].setAttribute('aria-hidden', String(i !== selected))
    })
    if (focus) choices[selected].focus({ preventScroll: true })
  }
  const takeControl = () => { manual = true; schedule() }
  const revealHash = () => {
    const index = choices.findIndex((choice, i) => location.hash === `#${choice.id}` || location.hash === `#${proofs[i].id}`)
    if (index >= 0) { takeControl(); select(index) }
  }
  choices.forEach((choice, i) => {
    choice.addEventListener('click', event => { event.preventDefault(); takeControl(); select(i) })
    choice.addEventListener('keydown', event => {
      const index = event.key === 'ArrowDown' || event.key === 'ArrowRight' ? selected + 1
        : event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? selected - 1
        : event.key === 'Home' ? 0 : event.key === 'End' ? choices.length - 1 : null
      if (index !== null) { event.preventDefault(); takeControl(); select(index, true) }
      if (event.key === ' ') { event.preventDefault(); takeControl(); select(i) }
    })
  })
  root.addEventListener('click', takeControl)
  root.addEventListener('pointerenter', () => { hovered = true; schedule() })
  root.addEventListener('pointerleave', () => { hovered = false; schedule() })
  root.addEventListener('focusin', () => { focused = true; schedule() })
  root.addEventListener('focusout', () => requestAnimationFrame(() => {
    focused = root.contains(document.activeElement); schedule()
  }))
  new IntersectionObserver(entries => {
    const ratio = entries[0].intersectionRatio
    const next = ratio >= VISIBLE_ENTER ? true : ratio < VISIBLE_EXIT ? false : visible
    if (next === visible) return
    visible = next
    schedule()
  }, { threshold: [VISIBLE_EXIT, VISIBLE_ENTER] }).observe(root)
  document.addEventListener('visibilitychange', schedule)
  reduced.addEventListener('change', schedule)
  window.addEventListener('hashchange', revealHash)
  root.classList.add('showcase-ready')
  select(0)
  revealHash()
}
