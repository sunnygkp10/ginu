// Progressive enhancement: content is readable before this module runs.
export function initEntrance() {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const reader = document.querySelector<HTMLElement>('.guide-reader')
  const targets = [...document.querySelectorAll<HTMLElement>('[data-reveal], .site-footer, .page-intro, .page-content > *, .contact-layout, .download-layout, .plan, .after-grid article, .guide-card, .lesson-section, .lesson-example, .lesson-navigation')]
  const observers: IntersectionObserver[] = []
  for (const root of [null, reader].filter((value, i, array) => array.indexOf(value) === i)) {
    const observer = new IntersectionObserver(entries => entries.forEach(entry => {
      if (!entry.isIntersecting) return
      const element = entry.target as HTMLElement
      element.classList.remove('reveal-pending')
      element.classList.add('reveal-arrived')
      observer.unobserve(element)
    }), { root, threshold: .02 })
    observers.push(observer)
    targets.filter(element => root ? root.contains(element) : !reader?.contains(element)).forEach(element => {
      if (!reduced.matches) element.classList.add('reveal-pending')
      observer.observe(element)
    })
  }
  const showAll = () => { if (reduced.matches) targets.forEach(element => element.classList.remove('reveal-pending')) }
  reduced.addEventListener('change', showAll)
  // Jump links and keyboard focus must never land on concealed content.
  document.addEventListener('focusin', event => (event.target as HTMLElement).closest('.reveal-pending')?.classList.remove('reveal-pending'))

  document.querySelectorAll<HTMLElement>('[data-count]').forEach(number => {
    const final = Number(number.dataset.count)
    let frame = 0
    const finish = () => { cancelAnimationFrame(frame); number.textContent = String(final) }
    reduced.addEventListener('change', () => { if (reduced.matches) finish() })
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return
      observer.disconnect()
      if (reduced.matches) return finish()
      const start = performance.now()
      const tick = (now: number) => {
        const progress = Math.min(1, (now - start) / 950)
        number.textContent = String(Math.round(final * (1 - Math.pow(1 - progress, 3))))
        if (progress < 1) frame = requestAnimationFrame(tick)
      }
      frame = requestAnimationFrame(tick)
    }, { threshold: .8 })
    observer.observe(number)
  })

  document.querySelectorAll<HTMLElement>('[data-story]').forEach(story => {
    // No pause control: the home page carried four of them and they read as a
    // row of media players on what is meant to be scenery. The illustrations
    // are decorative, and reduced motion still stops them outright — see
    // VoicePulse.astro for the same reasoning stated in full.
    let visible = false
    const update = () => {
      story.dataset.storyMotion = visible && !reduced.matches && !document.hidden ? 'running' : 'paused'
    }
    reduced.addEventListener('change', update)
    document.addEventListener('visibilitychange', update)
    new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; update() }, { threshold: .1 }).observe(story)
    update()
  })
}
