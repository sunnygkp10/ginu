/*
 * The home headline: three taglines, one showing at a time. All three are in
 * the page; this only moves data-current. It rotates every few seconds, holds
 * while the pointer or focus is inside it or the page is hidden or scrolled
 * away, can be paused with its own button, and under reduced motion does
 * nothing at all, so the first line stays put.
 */
const HOLD_MS = 5600

export function initHeroRotator() {
  const root = document.querySelector<HTMLElement>('[data-hero-rotator]')
  if (!root) return
  const lines = [...root.querySelectorAll<HTMLElement>('[data-hero-line]')]
  const dots = [...root.querySelectorAll<HTMLButtonElement>('[data-hero-dot]')]
  const tools = root.querySelector<HTMLElement>('[data-rotator-tools]')!
  const pause = root.querySelector<HTMLButtonElement>('[data-rotator-pause]')!
  const status = root.querySelector<HTMLElement>('[data-rotator-status]')!
  const reduced = matchMedia('(prefers-reduced-motion:reduce)')
  if (lines.length < 2) { tools.hidden = true; return }

  let current = 0, timer = 0, held = false, userPaused = false, visible = true
  const text = (i: number) => lines[i].textContent!.replace(/\s+/g, ' ').trim()
  const show = (i: number, announce: boolean) => {
    current = (i + lines.length) % lines.length
    lines.forEach((line, n) => line.toggleAttribute('data-current', n === current))
    dots.forEach((dot, n) => n === current ? dot.setAttribute('aria-current', 'true') : dot.removeAttribute('aria-current'))
    // Only a person's choice is announced; the automatic turn is silent.
    status.textContent = announce ? `Line ${current + 1} of ${lines.length}: ${text(current)}` : ''
  }
  const stop = () => { clearTimeout(timer); timer = 0 }
  const schedule = () => {
    stop()
    if (reduced.matches || held || userPaused || !visible || document.hidden) return
    timer = window.setTimeout(() => { show(current + 1, false); schedule() }, HOLD_MS)
  }
  const syncPause = () => {
    pause.hidden = reduced.matches
    pause.setAttribute('aria-pressed', String(userPaused))
    const label = userPaused ? 'Play the rotating headline' : 'Pause the rotating headline'
    pause.setAttribute('aria-label', label); pause.title = label
  }

  dots.forEach((dot, n) => dot.addEventListener('click', () => { show(n, true); schedule() }))
  pause.addEventListener('click', () => { userPaused = !userPaused; syncPause(); schedule() })
  root.addEventListener('pointerenter', () => { held = true; stop() })
  root.addEventListener('pointerleave', () => { held = root.matches(':focus-within'); schedule() })
  root.addEventListener('focusin', () => { held = true; stop() })
  root.addEventListener('focusout', () => { held = root.matches(':hover'); schedule() })
  document.addEventListener('visibilitychange', schedule)
  reduced.addEventListener('change', () => { if (reduced.matches) show(0, false); syncPause(); schedule() })
  new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; schedule() }, { threshold: .3 }).observe(root)
  syncPause(); schedule()
}
