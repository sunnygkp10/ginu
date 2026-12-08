import { durationToken } from '../lib/duration.mjs'

/** A content replacement fades out before reflow and settles to its new size.
 * Cancellation is per surface, so quick repeated input keeps the latest state. */
const pending = new WeakMap<HTMLElement, number>()
export async function transitionContent(surface: HTMLElement, update: () => void) {
  const version = (pending.get(surface) || 0) + 1
  pending.set(surface, version)
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) { update(); return }
  const style = getComputedStyle(surface)
  const duration = (token: string, fallback: number) => durationToken(style, token, fallback)
  const start = surface.getBoundingClientRect().height
  await surface.animate([{ opacity: 1 }, { opacity: .1 }], { duration: duration('--dur-exit', 120), fill: 'forwards' }).finished.catch(() => {})
  if (pending.get(surface) !== version) return
  surface.getAnimations().forEach(animation => animation.cancel())
  update()
  const end = surface.getBoundingClientRect().height
  surface.animate([{ height: `${start}px` }, { height: `${end}px` }], { duration: duration('--dur-arrival', 640), easing: style.getPropertyValue('--ease-out').trim() })
  await surface.animate([{ opacity: .1 }, { opacity: 1 }], { duration: duration('--dur-reveal', 280) }).finished.catch(() => {})
}
