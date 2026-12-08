// The hero's voice. One synthetic signal drives two things: the waveform bars
// on the canvas and the level of the glow behind the headline, so the page
// reads as one living thing rather than two unrelated animations.
//
// The signal is not a loop. Speech-shaped bursts of varying length and pitch
// are generated from a seeded pseudo-random walk, so the pattern never
// visibly repeats. Nothing here touches a microphone or plays audio.
export function initPulse() {
  const root = document.querySelector<HTMLElement>('[data-voice-pulse]')
  const canvas = root?.querySelector('canvas')
  const context = canvas?.getContext('2d')
  if (!root || !canvas || !context) return
  const glow = document.querySelector<HTMLElement>('[data-hero-glow]')
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const BARS = 56

  // A tiny deterministic generator: the same page always starts the same way,
  // and the sequence has no period short enough to notice.
  let seed = 0x9e3779b9
  const random = () => { seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5; return ((seed >>> 0) % 10000) / 10000 }

  // A phrase is a burst of voice: an envelope that rises, holds with tremor and
  // falls, then a gap before the next one. Lengths vary like sentences do.
  // Each phrase also gets its own starting phase and its own travel direction,
  // so one sweeps left and the next sweeps right from somewhere else along the
  // band. Without those two the same shape swept the same way every time, and
  // the eye learned it within a couple of phrases.
  let phraseStart = 0, phraseLength = 1.6, phraseGap = .5, phraseTone = 1
  let phrasePhase = 0, phraseDirection = 1, phraseSpread = 1
  const nextPhrase = (now: number) => {
    phraseStart = now + phraseGap
    // Both of these are skewed, not flat. A flat .25-1.35s gap is technically
    // random and still reads as a metronome, because every pause comes out
    // roughly the same length. Speech is mostly short gaps with an occasional
    // long one — a comma against a full stop — so the cube pushes the mass
    // down to a fifth of a second and leaves a long tail out past three.
    phraseLength = .4 + Math.pow(random(), 1.7) * 3.4
    phraseGap = .1 + Math.pow(random(), 3) * 3.9
    phraseTone = .7 + random() * .8
    phrasePhase = random() * 6.283
    phraseDirection = random() < .5 ? -1 : 1
    phraseSpread = .75 + random() * .6
  }

  const envelope = (t: number) => {
    const local = t - phraseStart
    if (local < 0) return 0
    if (local > phraseLength) { nextPhrase(t); return 0 }
    // Speech starts sooner than it stops. The attack stays shorter than the
    // release, but not so short that a phrase snaps on — at .05 the band
    // strobed like a string of fairy lights rather than reading as a voice.
    const attack = Math.min(1, local / .16)
    const release = Math.min(1, (phraseLength - local) / .5)
    const tremor = .84 + .16 * Math.sin(local * 4.5 * phraseTone) * Math.sin(local * 1.4)
    return attack * release * tremor
  }

  // Per-bar heights blend a few travelling waves; the envelope decides how much
  // of that reaches the screen. Idle is a hairline so the band never vanishes.
  //
  // What matters here is the dynamic RANGE, not the bar count or the spacing.
  // This previously carried four stacked floors — an idle of .06, a wave floor
  // of .25, a 3px minimum bar and a .45 minimum alpha — so the quietest bar was
  // still a quarter tall and half opaque, and the thing shimmered instead of
  // pulsing. Sound has silence in it. Every floor here is now a hairline.
  //
  // The speeds below are deliberately slow. The first pass ran the travelling
  // terms at 7 and 5.2 radians a second against a spatial frequency of 23
  // across 56 bars, which made neighbouring bars disagree several times a
  // second — read as flicker, not speech. Roughly a third of that, over a
  // coarser spatial pattern, gives a shape the eye can follow.
  const heights = new Float32Array(BARS)
  let level = 0
  const sample = (t: number) => {
    const target = envelope(t)
    level += (target - level) * (target > level ? .16 : .08)
    const idle = .012 + .006 * Math.sin(t * 1.1)
    const travel = t * phraseDirection
    for (let i = 0; i < BARS; i++) {
      const x = i / (BARS - 1), centre = 1 - Math.abs(x - .5) * 1.6
      // Two dials, and they are not the same one. How fast a single bar
      // changes is flicker; how much neighbouring bars differ is whether the
      // thing reads as a wave at all. The x multipliers are the second dial
      // and they are high on purpose — coarsening them along with the time
      // terms is what flattened this into an even block of thickness. The
      // travel coefficients stay slow.
      const raw = .5 + .5 * Math.sin(x * 14 * phraseSpread + travel * 2.1 + phrasePhase)
        * Math.sin(x * 29 * phraseTone - travel * 1.5 + phrasePhase * .5)
        * Math.cos(x * 6.5 + travel * .6)
      // The product of three oscillators clusters hard around .5, which is the
      // other half of the flatness. Pull it apart about the middle so tall
      // bars go taller and short ones drop away, then clamp.
      const spread = Math.min(1, Math.max(0, .5 + (raw - .5) * 2.1))
      const wave = spread * spread * (3 - 2 * spread)
      heights[i] = idle + level * Math.max(.08, centre) * (.02 + 1.2 * wave)
    }
    return level
  }

  const paint = () => {
    const ratio = Math.min(2, devicePixelRatio || 1)
    const width = canvas.clientWidth, height = canvas.clientHeight
    if (canvas.width !== width * ratio || canvas.height !== height * ratio) { canvas.width = width * ratio; canvas.height = height * ratio }
    context.setTransform(ratio, 0, 0, ratio, 0, 0)
    context.clearRect(0, 0, width, height)
    const gap = width / BARS, bar = Math.max(2, gap * .42), mid = height / 2
    const colour = getComputedStyle(root).getPropertyValue('--listening').trim() || '#83c9aa'
    context.fillStyle = colour
    for (let i = 0; i < BARS; i++) {
      const h = Math.max(1.5, Math.min(1, heights[i]) * height * .92)
      const x = i * gap + (gap - bar) / 2
      context.globalAlpha = .1 + Math.min(1, heights[i]) * .9
      context.beginPath()
      context.roundRect(x, mid - h / 2, bar, h, bar / 2)
      context.fill()
    }
    context.globalAlpha = 1
  }

  // No `paused` flag any more: the pause control is gone (VoicePulse.astro
  // says why). What remains are the two stops that were never the user's to
  // make — off screen, and hidden tab — plus reduced motion, which holds the
  // resting frame instead of animating it.
  let visible = false, frame = 0, start = 0
  const tick = (now: number) => {
    if (!start) start = now
    const t = (now - start) / 1000
    const current = sample(t)
    paint()
    glow?.style.setProperty('--pulse-level', current.toFixed(3))
    frame = requestAnimationFrame(tick)
  }
  const still = () => {
    // The resting frame: a quiet mid-phrase, the same every time.
    phraseStart = 0; phraseLength = 4; level = .55
    for (let i = 0; i < BARS; i++) { const x = i / (BARS - 1); heights[i] = .12 + .55 * (1 - Math.abs(x - .5) * 1.5) * (.5 + .5 * Math.sin(x * 19)) }
    paint()
    glow?.style.setProperty('--pulse-level', '0.45')
  }
  const update = () => {
    cancelAnimationFrame(frame); frame = 0
    const running = visible && !reduced.matches && !document.hidden
    root.dataset.pulseMotion = running ? 'running' : 'paused'
    if (running) frame = requestAnimationFrame(tick)
    else if (reduced.matches || !start) still()
  }
  reduced.addEventListener('change', update)
  document.addEventListener('visibilitychange', update)
  addEventListener('resize', () => { if (!frame) paint() }, { passive: true })
  new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; update() }, { threshold: .05 }).observe(root)
  still()
  update()
}
