export function initBody() {
  const body = document.querySelector<HTMLElement>('.marketing-body')
  if (!body) return
  const reduced = matchMedia('(prefers-reduced-motion: reduce)')
  const updateMotion = () => body.classList.toggle('motion-ready', !reduced.matches)
  reduced.addEventListener('change', updateMotion)
  updateMotion()
  initFeatureCards(body, reduced)
  if (!reduced.matches) body.querySelectorAll('[data-arrival]').forEach(element => element.classList.add('arriving'))

  // The image is an actual link; a directional edge reinforces its click target.
  // Classes avoid inline styles, preserving the site's self-only CSP.
  const product = body.querySelector<HTMLElement>('[data-product-link]')
  const edgeClasses = ['pointer-near-top', 'pointer-near-right', 'pointer-near-bottom', 'pointer-near-left']
  product?.addEventListener('pointermove', event => {
    if (reduced.matches || event.pointerType !== 'mouse') return
    const box = product.getBoundingClientRect()
    const distances = [event.clientY - box.top, box.right - event.clientX, box.bottom - event.clientY, event.clientX - box.left]
    const nearestEdge = distances.indexOf(Math.min(...distances))
    edgeClasses.forEach((name, edge) => product.classList.toggle(name, edge === nearestEdge))
  })
  product?.addEventListener('pointerleave', () => product.classList.remove(...edgeClasses))
}

function initFeatureCards(body: HTMLElement, reduced: MediaQueryList) {
  const root = body.querySelector<HTMLElement>('[data-feature-cards]')
  if (!root) return
  // No pause control here either; see entrance.ts and VoicePulse.astro.
  const update = () => {
    root.dataset.cardsMotion = reduced.matches || document.hidden ? 'paused' : 'running'
  }
  reduced.addEventListener('change', update)
  document.addEventListener('visibilitychange', update)
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) entry.target.toggleAttribute('data-card-visible', entry.isIntersecting)
  }, { threshold: .15 })
  root.querySelectorAll('[data-card]').forEach(card => observer.observe(card))
  update()
}
