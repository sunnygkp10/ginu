/**
 * Every absolute URL derives from {origin} (§10.7 rule 1, task 1.5). These are
 * the helpers a page uses; test/build.test.mjs proves the built HTML follows
 * them when the token changes.
 */

import assert from 'node:assert/strict'
import test from 'node:test'

import { origin } from '../src/lib/entity.mjs'
import { absoluteUrl, canonicalUrl, feedUrl } from '../src/lib/urls.mjs'

test('a root-relative path becomes an absolute URL on {origin}', () => {
  assert.equal(absoluteUrl('/pricing'), `${origin}/pricing`)
  assert.equal(absoluteUrl('/'), `${origin}/`)
})

test('a social image URL is absolute, because a card will not take a relative one', () => {
  assert.equal(absoluteUrl('/_assets/card.png'), `${origin}/_assets/card.png`)
})

test('the canonical link and the feed both come from the same token', () => {
  assert.equal(canonicalUrl('/guide/quickstart'), `${origin}/guide/quickstart`)
  assert.equal(feedUrl(), `${origin}/releases/feed.xml`)
})

test('a trailing slash is dropped, so one page has one address', () => {
  assert.equal(canonicalUrl('/pricing/'), `${origin}/pricing`)
})

test('a path that is not root-relative is refused rather than guessed at', () => {
  assert.throws(() => absoluteUrl('pricing'), /root-relative/)
  assert.throws(() => absoluteUrl('https://example.test/pricing'), /root-relative/)
})
