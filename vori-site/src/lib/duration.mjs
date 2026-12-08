/**
 * Reading a motion token back out of the stylesheet, in milliseconds.
 *
 * src/styles/motion.css is written in `ms`, but a CSS time is a value, not a
 * string: the production minifier is free to emit `2s` where the source said
 * `2000ms`, and it does. The browser cannot tell the difference. `parseFloat`
 * can only see the number, so it reads two — and a two-second carousel becomes
 * a two-millisecond one.
 *
 * `astro dev` serves the stylesheet unminified, so a bare parseFloat is
 * correct in development and wrong in every deployed build. That asymmetry is
 * why this lives in one place and why scripts/lint-motion.mjs makes reading a
 * token any other way a build failure.
 */

const TIME = /^\s*(-?(?:\d+\.?\d*|\.\d+))(ms|s)?\s*$/i

/**
 * A CSS time in milliseconds, or the fallback if the value is missing or is
 * not a time. A zero or negative duration is treated as absent: every caller
 * wants a duration to animate over, and none of them wants a busy loop.
 */
export function cssMilliseconds(value, fallback) {
  const time = TIME.exec(String(value ?? ''))
  if (!time) return fallback
  const milliseconds = Number(time[1]) * (time[2]?.toLowerCase() === 's' ? 1000 : 1)
  return Number.isFinite(milliseconds) && milliseconds > 0 ? milliseconds : fallback
}

/** The same, read straight off a computed style. */
export function durationToken(style, token, fallback) {
  return cssMilliseconds(style.getPropertyValue(token), fallback)
}
