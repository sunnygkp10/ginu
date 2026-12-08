export function initHomeStory() {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const update = () => document.documentElement.toggleAttribute('data-home-enhanced', !reduced.matches)
  const observer = new IntersectionObserver(entries => entries.forEach(entry => {
    if (!entry.isIntersecting) return
    entry.target.setAttribute('data-arrived', '')
    observer.unobserve(entry.target)
  }), { threshold: .04 })
  document.querySelectorAll('[data-home-stage]').forEach(stage => observer.observe(stage))
  reduced.addEventListener('change', update)
  update()
}

// The memory-section photo is a CSS background, so loading="lazy" cannot defer it.
// It stays off until this runs (after the page has loaded and the first hero photo
// is in), then it is fetched ahead of the scroll: people reach it straight away.
// Resolves when the file has arrived, or after a few seconds either way.
export function loadMemoryPhoto(): Promise<void> {
  const section = document.querySelector('.local-story')
  if (!section || section.hasAttribute('data-near')) return Promise.resolve()
  return new Promise(resolve => {
    const done = () => { observer.disconnect(); window.clearTimeout(giveUp); resolve() }
    const observer = new PerformanceObserver(list => { if (list.getEntries().some(entry => entry.name.includes('local-desk'))) done() })
    observer.observe({ type: 'resource', buffered: true })
    const giveUp = window.setTimeout(done, 4000)
    section.setAttribute('data-near', '')
  })
}
