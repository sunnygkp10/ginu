/**
 * The "Built around you" showcase, proved in a browser against the built site.
 *
 * These checks have to run over dist/, not over the source. The defect they
 * exist to catch only exists after the CSS minifier rewrites
 * `--loop-showcase: 2000ms` as `2s`: identical to the browser, an eight
 * hundredth of it to `parseFloat`. `astro dev` serves the stylesheet
 * unminified, so the carousel behaves perfectly in development and strobes at
 * roughly two hundred panel changes a second on the deployed page. A test that
 * read the source, or that drove the dev server, would have stayed green
 * through the whole thing.
 *
 * The viewport is deliberately short. That is where the flashing was reported,
 * and a tall window hides how bad it looks by putting most of the section
 * off-screen.
 *
 * The build runs once in before(); the package's test script passes
 * --test-concurrency=1, so this never overlaps another file's build.
 */

import assert from 'node:assert/strict'
import test, { after, before } from 'node:test'
import path from 'node:path'
import { chromium } from 'playwright'

import { PACKAGE_ROOT, run, serveDirectory } from './helpers.mjs'

const DIST = path.join(PACKAGE_ROOT, 'dist')
const VIEWPORT = { width: 1440, height: 450 }

let site
let browser

before(async () => {
  const built = run(['scripts/build.mjs'])
  assert.equal(built.status, 0, `the build failed:\n${built.output}`)
  site = await serveDirectory(DIST)
  browser = await chromium.launch()
}, { timeout: 120_000 })

after(async () => {
  await browser?.close()
  await site?.close()
})

/** A homepage scrolled to the showcase, with the carousel already running. */
async function showcase({ reducedMotion = 'no-preference' } = {}) {
  const context = await browser.newContext({ viewport: VIEWPORT, reducedMotion })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(site.origin, { waitUntil: 'networkidle' })
  await page.locator('[data-showcase]').scrollIntoViewIfNeeded()
  await page.waitForTimeout(400)
  return { page, errors, close: () => context.close() }
}

/**
 * Watches the carousel for a while and reports what it did, sampling once per
 * animation frame so a defect that lives between frames cannot hide.
 */
function watch(page, frames) {
  return page.evaluate((count) => new Promise((resolve) => {
    const proofs = [...document.querySelectorAll('.showcase-proof')]
    const activeCounts = new Set()
    let changes = 0
    let previous = null
    let dimmestSettled = 1
    let framesSeen = 0
    const tick = () => {
      const live = proofs.filter((proof) => !proof.hasAttribute('hidden'))
      activeCounts.add(live.length)
      const active = live[0]
      if (active && active !== previous) {
        changes++
        previous = active
      }
      framesSeen++
      if (framesSeen > 45 && live.length === 1) {
        // Past the opening crossfade, the one live panel is what the reader
        // looks at, so it has to be fully opaque between changes.
        const settled = proofs.every((proof) => proof.getAnimations().length === 0)
        if (settled) dimmestSettled = Math.min(dimmestSettled, Number(getComputedStyle(active).opacity))
      }
      if (framesSeen < count) requestAnimationFrame(tick)
      else resolve({
        changes,
        activeCounts: [...activeCounts],
        dimmestSettled,
        auto: document.querySelector('[data-showcase]').hasAttribute('data-auto'),
      })
    }
    requestAnimationFrame(tick)
  }), frames)
}

test('the showcase auto-rotates, and never strobes', async () => {
  const { page, errors, close } = await showcase()
  try {
    // 180 frames is about three seconds: one or two deliberate changes at the
    // two-second dwell, and nothing like a per-frame flicker.
    const seen = await watch(page, 180)
    assert.equal(seen.auto, true, 'the carousel is not auto-rotating at a short viewport')
    assert.deepEqual(seen.activeCounts, [1], 'more or fewer than one panel was live on some frame')
    assert.ok(seen.changes <= 3, `the active panel changed ${seen.changes} times in three seconds; the dwell is meant to be two seconds`)
    assert.equal(seen.dimmestSettled, 1, `the active panel settled at opacity ${seen.dimmestSettled}; an active panel the reader cannot see is the defect`)
    assert.deepEqual(errors, [])
  } finally {
    await close()
  }
})

test('the active panel is the only one whose illustration is animating', async () => {
  const { page, close } = await showcase()
  try {
    const states = await page.evaluate(() => [...document.querySelectorAll('.showcase-proof')].map((proof) => ({
      id: proof.id,
      hidden: proof.hasAttribute('hidden'),
      running: proof.getAnimations({ subtree: true })
        .filter((animation) => animation.animationName && animation.playState === 'running').length,
    })))
    assert.equal(states.filter((proof) => !proof.hidden).length, 1)
    for (const proof of states.filter((proof) => proof.hidden)) {
      assert.equal(proof.running, 0, `${proof.id} is concealed but still running ${proof.running} animations`)
    }
  } finally {
    await close()
  }
})

test('reduced motion holds one panel still', async () => {
  const { page, close } = await showcase({ reducedMotion: 'reduce' })
  try {
    const seen = await watch(page, 120)
    assert.equal(seen.auto, false, 'the carousel auto-rotates under prefers-reduced-motion')
    assert.equal(seen.changes, 1, 'the panel changed under prefers-reduced-motion')
    assert.deepEqual(seen.activeCounts, [1])
    assert.equal(seen.dimmestSettled, 1)
  } finally {
    await close()
  }
})

/**
 * Scrolls the section to sit at 30-50% visible — half into frame — then
 * nudges the scroll position back and forth across the old single 0.35
 * cutoff every 150ms, forever, while it samples which panel is live once per
 * frame. That nudge is a stand-in for the sub-pixel noise a real page
 * produces while parked here: another section's entrance animation
 * reflowing, momentum scroll settling, a font swap. The reader's input has
 * stopped; the geometry keeps twitching regardless, and it never lets up for
 * as long as they stay at this scroll position.
 */
function watchWhilePartlyVisible(page, frames) {
  return page.evaluate((count) => new Promise((resolve) => {
    const el = document.querySelector('[data-showcase]')
    const proofs = [...document.querySelectorAll('.showcase-proof')]
    const rect = el.getBoundingClientRect()
    const base = window.scrollY + rect.top
    const ratioToScrollY = (ratio) => base - (window.innerHeight - ratio * rect.height)
    let framesSeen = 0
    let step = 0
    const jitter = () => {
      window.scrollTo(0, ratioToScrollY(step % 2 === 0 ? 0.30 : 0.40))
      step++
      if (framesSeen < count) setTimeout(jitter, 150)
    }
    const activeCounts = new Set()
    let changes = 0
    let previous = null
    const tick = () => {
      const live = proofs.filter((proof) => !proof.hasAttribute('hidden'))
      activeCounts.add(live.length)
      const active = live[0]
      if (active && active !== previous) { changes++; previous = active }
      framesSeen++
      if (framesSeen < count) requestAnimationFrame(tick)
      else resolve({ changes, activeCounts: [...activeCounts] })
    }
    jitter()
    requestAnimationFrame(tick)
  }), frames)
}

test('partial visibility does not freeze or race the auto-advance', async () => {
  const { page, errors, close } = await showcase()
  try {
    // 300 frames is five seconds: at the two-second dwell that is two
    // deliberate changes, once the boundary noise is correctly ignored.
    const seen = await watchWhilePartlyVisible(page, 300)
    assert.deepEqual(seen.activeCounts, [1], 'more or fewer than one panel was live while the section sat at 30-50% visible')
    assert.ok(seen.changes >= 2, `the active panel changed only ${seen.changes} time(s) in five seconds of scroll noise at 30-50% visible — the carousel froze on the boundary instead of riding out the jitter`)
    assert.ok(seen.changes <= 4, `the active panel changed ${seen.changes} times in five seconds of scroll noise at 30-50% visible; the dwell is meant to be two seconds`)
    assert.deepEqual(errors, [])
  } finally {
    await close()
  }
})
