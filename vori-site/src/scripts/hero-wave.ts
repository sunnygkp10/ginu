/*
 * The hero's background: a fine, even dot grid, full window width, fading out
 * into the product film. Every few seconds a slow wave crosses it left to
 * right, lifting the dots it passes and turning them ginger, with an
 * envelope like speech, a few syllable-shaped bursts and then calm, so it
 * reads as a voice going by. Near a mouse the dots lift, gently, as if the
 * cursor were speaking into them.
 *
 * At rest this is graph paper: every dot on a device pixel, one colour, one
 * low opacity. Behind the text column and the phone the dots move less and sit
 * fainter, so the type never competes with them. Canvas and rAF, no library.
 * It draws nothing while off screen or while the tab is hidden; under reduced
 * motion it draws the static grid once; a touch screen gets the wave but no
 * pointer reaction.
 */
const SPACING = 20          // CSS px between dots
const RADIUS = .9           // 1.8 px dots, as in the app's Home dot grid
const INK = [58, 52, 44]    // a warm graphite
const GINGER = [179, 86, 26] // the site's --accent: a passing wave turns the dots ginger
const TINTS = 4             // colour steps from graphite to ginger
const REST_ALPHA = .2
const PEAK_ALPHA = .55
const MAX_LIFT = 7        // px a dot is displaced at the loudest point of a wave
const WAVE_SPEED = 300      // px per second
const LEVELS = 8            // alpha buckets, so a frame is a handful of fills, not thousands
const REACH = 150           // px, how far the pointer's voice carries

type Burst = { at: number; width: number; gain: number }
type Wave = { start: number; length: number; bursts: Burst[]; phase: number }

const smooth = (a: number, b: number, x: number) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t) }

export function initHeroWave() {
  const canvas = document.querySelector<HTMLCanvasElement>('[data-hero-wave]')
  const section = canvas?.parentElement
  if (!canvas || !section) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  const reduced = matchMedia('(prefers-reduced-motion:reduce)')

  let w = 0, h = 0, dpr = 1, cols = 0, rows = 0, x0 = 0, y0 = 0
  let calm = new Float32Array(0)      // per dot: 1 in the open, lower behind text and the phone
  let onScreen = true, raf = 0, wave: Wave | null = null, nextWave = 0, drawnStatic = false
  let px = -1e4, py = -1e4, pointer = 0, pointerTarget = 0, last = 0

  const makeWave = (now: number): Wave => {
    const length = 2.2 + Math.random() * .5
    const count = 3 + Math.floor(Math.random() * 3)
    const bursts: Burst[] = []
    for (let i = 0; i < count; i++) bursts.push({ at: (i + .5 + (Math.random() - .5) * .5) / count * length, width: .16 + Math.random() * .14, gain: .55 + Math.random() * .45 })
    return { start: now, length, bursts, phase: Math.random() * 6.28 }
  }
  // The speech envelope at `s` seconds into a wave: the loudest nearby burst, shaped like a hump.
  const envelope = (wv: Wave, s: number) => {
    let e = 0
    for (const b of wv.bursts) { const u = (s - b.at) / b.width; if (u > -1 && u < 1) e = Math.max(e, b.gain * (.5 + .5 * Math.cos(Math.PI * u))) }
    return e
  }

  const measure = () => {
    const rect = section.getBoundingClientRect()
    const frame = section.querySelector<HTMLElement>('.hero-frame')
    w = window.innerWidth
    h = Math.round((frame ? frame.getBoundingClientRect().top - rect.top : rect.height) + 90)
    dpr = Math.min(2, window.devicePixelRatio || 1)
    canvas.style.height = `${h}px`
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr)
    cols = Math.floor(w / SPACING); rows = Math.floor(h / SPACING)
    x0 = (w - (cols - 1) * SPACING) / 2; y0 = SPACING / 2 + 2
    // Where the type and the phone are, in canvas coordinates; the grid eases back around them.
    const cx = canvas.getBoundingClientRect()
    // The text's own lines (not its whole grid column), and the phone.
    const boxes = [...section.querySelectorAll<HTMLElement>('.hero-text > *, .hero-phone')].map(el => el.getBoundingClientRect()).filter(b => b.width > 0)
    calm = new Float32Array(cols * rows)
    for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
      const x = x0 + c * SPACING + cx.left, y = y0 + r * SPACING + cx.top
      let d = 1e9
      for (const b of boxes) d = Math.min(d, Math.hypot(Math.max(b.left - x, 0, x - b.right), Math.max(b.top - y, 0, y - b.bottom)))
      calm[r * cols + c] = .2 + .8 * smooth(8, 64, d)
    }
    drawnStatic = false
    draw(performance.now() / 1000)
  }

  const draw = (now: number) => {
    const moving = !!wave || pointer > .004
    if (!moving && drawnStatic) return
    drawnStatic = !moving
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, w, h)
    const buckets: Path2D[] = Array.from({ length: (LEVELS + 1) * (TINTS + 1) }, () => new Path2D())
    const used = new Set<number>()
    const waveAge = wave ? now - wave.start : 0
    for (let r = 0; r < rows; r++) {
      const vy = 1 - .5 * smooth(.25, 1, Math.abs(r * SPACING - h * .42) / (h * .55))   // the voice is strongest across the middle
      for (let c = 0; c < cols; c++) {
        const k = calm[r * cols + c]
        let x = x0 + c * SPACING, y = y0 + r * SPACING, lift = 0, glow = 0, warm = 0
        if (wave) {
          const s = waveAge - (x - 0) / WAVE_SPEED
          const e = envelope(wave, s)
          if (e > 0) { const swing = Math.sin(s * 14 + wave.phase); lift += swing * e * MAX_LIFT * vy; glow = Math.max(glow, e * (.5 + .5 * Math.abs(swing)) * vy); warm = glow }
        }
        if (pointer > .004) {
          const dx = x - px, dy = y - py, d = Math.hypot(dx, dy)
          if (d < REACH) { const f = (1 - d / REACH) ** 2 * pointer; lift -= f * 3.2 + Math.sin(d * .05 - now * 5) * f * 1.1; glow = Math.max(glow, f * .8); warm = Math.max(warm, f) }
        }
        y += lift * k
        const a = (REST_ALPHA * (.55 + .45 * k) + (PEAK_ALPHA - REST_ALPHA) * glow * k)
        const level = Math.min(LEVELS, Math.round((a / PEAK_ALPHA) * LEVELS))
        const big = glow * k > .5 ? .2 : 0
        if (!lift && !glow) { x = Math.round(x * dpr) / dpr; y = Math.round(y * dpr) / dpr }
        const key = level * (TINTS + 1) + Math.min(TINTS, Math.round(Math.min(1, warm * k * 1.6) * TINTS))
        buckets[key].moveTo(x + RADIUS + big, y); buckets[key].arc(x, y, RADIUS + big, 0, 6.2832)
        used.add(key)
      }
    }
    for (const key of used) {
      const level = Math.floor(key / (TINTS + 1)), t = (key % (TINTS + 1)) / TINTS
      const rgb = INK.map((v, i) => Math.round(v + (GINGER[i] - v) * t)).join(',')
      ctx.fillStyle = `rgba(${rgb},${(level / LEVELS * PEAK_ALPHA).toFixed(3)})`; ctx.fill(buckets[key])
    }
  }

  const frame = (t: number) => {
    raf = 0
    const now = t / 1000, dt = Math.min(.1, now - (last || now)); last = now
    if (!wave && now >= nextWave) wave = makeWave(now)
    if (wave && now - wave.start > wave.length + w / WAVE_SPEED + .4) { wave = null; nextWave = now + 4.5 + Math.random() * 3 }
    pointer += (pointerTarget - pointer) * Math.min(1, dt * (pointerTarget > pointer ? 6 : 3.5))
    if (pointerTarget === 0 && pointer < .004) pointer = 0
    draw(now)
    run()
  }
  const run = () => {
    const should = onScreen && !document.hidden && !reduced.matches
    if (should && !raf) { last = 0; raf = requestAnimationFrame(frame) }
    else if (!should && raf) { cancelAnimationFrame(raf); raf = 0 }
  }

  addEventListener('pointermove', e => {
    if (e.pointerType === 'touch' || reduced.matches) return
    const r = canvas.getBoundingClientRect()
    px = e.clientX - r.left; py = e.clientY - r.top
    pointerTarget = py > -REACH && py < h + REACH ? 1 : 0
  }, { passive: true })
  document.documentElement.addEventListener('pointerleave', () => { pointerTarget = 0 })
  addEventListener('blur', () => { pointerTarget = 0 })

  nextWave = performance.now() / 1000 + 1.4
  new ResizeObserver(measure).observe(section)
  new IntersectionObserver(([entry]) => { onScreen = entry.isIntersecting; run() }).observe(canvas)
  document.addEventListener('visibilitychange', run)
  reduced.addEventListener('change', () => { wave = null; pointerTarget = pointer = 0; drawnStatic = false; measure(); run() })
  document.fonts?.ready.then(measure)
  measure(); run()
}
