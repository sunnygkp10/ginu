/**
 * The page kit's script (htmlpad design §5.3–5.4, §6.4–6.5): the only
 * script a page frame ever runs. The host writes it into the document with
 * a per-mount nonce, first after the policy, and the policy admits nothing
 * else — no author `<script>`, no `on*` handler, no `javascript:` URL.
 *
 * Kept as the exact source string that ships, not a function stringified
 * at build time, so the tests run the same bytes the frame runs and no
 * build step can rename or instrument it.
 *
 * What it does: the handshake and the heartbeat (task 2.7), and `goto`
 * (task 2.8, below).
 *
 *   1. On load it registers a one-time `message` listener on its window.
 *   2. The host posts `{t: "hello"}` from its own window with one port of
 *      a fresh `MessageChannel` transferred. The kit takes that port,
 *      keeps it in this closure, stops listening on the window, and
 *      answers `{t: "ready", kit, anchors}` on the port.
 *   3. From then on it talks only on the port: `{t: "beat"}` once a
 *      second, `{t: "error", message}` (capped at 200 characters) for
 *      anything it catches.
 *
 * Host messages arrive on the port and go through `on`, a closed table:
 * a message whose `t` is not in it is ignored. The table is filled by the
 * parts of the kit that act on the page (cues, freeze, pointing).
 */

/** The kit's version, reported on `ready`. */
export const KIT_VERSION = '2';

/** The kit's core: the handshake, the heartbeat, error reporting and the
 *  message table. Not a whole script on its own — `kitScript` wraps it,
 *  and the parts after it, in one closure, so nothing the kit holds (the
 *  port above all) is reachable from the document. */
const KIT_CORE = String.raw`
  'use strict';
  var VERSION = '${KIT_VERSION}';
  var ID = /^[a-z][a-z0-9-]{0,39}$/;
  var port = null;
  var on = {};
  var whenReady = [];

  function isAnchor(el) {
    if (!el || el.nodeType !== 1 || !ID.test(el.id || '')) return false;
    if (el.hasAttribute('data-anchor')) return true;
    var up = el.parentElement;
    return el.tagName === 'SECTION' && !!up && up.tagName === 'ARTICLE';
  }

  function send(m) {
    if (!port) return;
    try { port.postMessage(m); } catch (e) { /* the host has gone */ }
  }
  function report(err) {
    var text = '';
    try { text = String((err && err.message) || err || 'error'); } catch (e) { text = 'error'; }
    send({ t: 'error', message: text.slice(0, 200) });
  }
  function anchors() {
    var out = [];
    var els = document.querySelectorAll('article > section[id], [data-anchor][id]');
    for (var i = 0; i < els.length; i++) {
      var id = els[i].id;
      if (ID.test(id) && out.indexOf(id) < 0) out.push(id);
    }
    return out;
  }
  function fromHost(e) {
    var d = e.data;
    if (!d || typeof d !== 'object' || typeof d.t !== 'string') return;
    var fn = Object.prototype.hasOwnProperty.call(on, d.t) ? on[d.t] : null;
    if (!fn) return;
    try { fn(d); } catch (err) { report(err); }
  }
  function hello(e) {
    if (e.source !== window.parent) return;
    var d = e.data;
    if (!d || d.t !== 'hello' || !e.ports || !e.ports[0]) return;
    window.removeEventListener('message', hello);
    port = e.ports[0];
    port.onmessage = fromHost;
    send({ t: 'ready', kit: VERSION, anchors: anchors() });
    setInterval(function () { send({ t: 'beat' }); }, 1000);
    for (var i = 0; i < whenReady.length; i++) {
      try { whenReady[i](); } catch (err) { report(err); }
    }
  }
  window.addEventListener('message', hello);
  window.addEventListener('error', function (e) { report(e.error || e.message); });
`;

/**
 * `goto(id, instant)` (design §6.4), the kit's side of a cue. Idempotent:
 *
 *   1. Find the anchor. Missing: post `miss` and change nothing.
 *   2. `data-state="current"` on it, `"done"` on every anchor of an earlier
 *      step, `"todo"` on every anchor of a later step (anchors of the same
 *      step, the section holding it among them, carry none), and
 *      `data-step-now="k"` on the article.
 *   3. Scroll it into view with its top `GOTO_OFFSET_PX` below the frame
 *      edge: smooth, or instant when the cue says so or the reader prefers
 *      reduced motion — unless the reader scrolled by hand in the last
 *      `GOTO_HOLD_MS`, when only the highlight moves.
 *
 * A step is the anchor's nearest `data-step` (an explainer's own sequence)
 * when the page uses any; otherwise the number of the top-level section
 * holding it.
 */
const KIT_GOTO = String.raw`
  var HOLD_MS = 3000;
  var OFFSET_PX = 24;
  var lastManual = -Infinity;
  function manual() { lastManual = Date.now(); }
  window.addEventListener('wheel', manual, { passive: true });
  window.addEventListener('touchmove', manual, { passive: true });
  window.addEventListener('keydown', function (e) {
    if (/^(Arrow|Page|Home$|End$| $)/.test(e.key || '')) manual();
  });

  function article() { return document.querySelector('article'); }
  function stepOf(el, stepped, sections) {
    if (stepped) {
      var s = el.closest('[data-step]');
      return s ? (parseInt(s.getAttribute('data-step'), 10) || 0) : 0;
    }
    var sec = el.closest('article > section');
    return sec ? sections.indexOf(sec) + 1 : 0;
  }

  // SLIDE MODE: an explainer shows the one section Ginu is on. The kit
  // turns it on (the article's data-slides) only once it is running, so a
  // frame whose kit never started keeps every section visible.
  var slideSecs = null;
  var cur = -1;
  var nav = null;
  var navCount = null;
  var navPrev = null;
  var navNext = null;
  function slideRoot() {
    var art = article();
    if (!art || art.getAttribute('data-page') !== 'explainer') return null;
    if (art.getAttribute('data-layout') === 'scroll') return null;
    return art;
  }
  function reduced() {
    try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }
    catch (e) { return false; }
  }
  function showSlide(i, instant) {
    if (!slideSecs || i === cur || i < 0 || i >= slideSecs.length) return false;
    var prev = cur >= 0 ? slideSecs[cur] : null;
    var next = slideSecs[i];
    for (var k = 0; k < slideSecs.length; k++) slideSecs[k].removeAttribute('data-leaving');
    if (prev) {
      prev.removeAttribute('data-active');
      if (!instant && !reduced()) {
        prev.setAttribute('data-leaving', '');
        var gone = function () { prev.removeAttribute('data-leaving'); };
        prev.addEventListener('animationend', gone, { once: true });
        setTimeout(gone, 600);
      }
    }
    next.setAttribute('data-active', '');
    cur = i;
    var art = article();
    art.setAttribute('data-slide', String(i + 1));
    if (navCount) navCount.textContent = (i + 1) + ' / ' + slideSecs.length;
    if (navPrev) navPrev.disabled = i === 0;
    if (navNext) navNext.disabled = i === slideSecs.length - 1;
    window.scrollTo(0, 0);
    return true;
  }
  function stepBy(d) {
    if (!slideSecs) return;
    var i = Math.max(0, Math.min(slideSecs.length - 1, cur + d));
    if (i === cur) return;
    goto(slideSecs[i].id, false);
    send({ t: 'view', id: slideSecs[i].id });
  }
  function button(text, label, d) {
    var b = document.createElement('button');
    b.type = 'button';
    b.textContent = text;
    b.setAttribute('aria-label', label);
    b.addEventListener('click', function () { stepBy(d); });
    return b;
  }
  function initSlides() {
    var art = slideRoot();
    if (!art || slideSecs) return;
    var secs = [];
    for (var i = 0; i < art.children.length; i++) {
      if (art.children[i].tagName === 'SECTION') secs.push(art.children[i]);
    }
    if (!secs.length) return;
    slideSecs = secs;
    for (var j = 0; j < secs.length; j++) {
      var heading = secs[j].querySelector('h2');
      if (heading) heading.setAttribute('data-n', (j < 9 ? '0' : '') + (j + 1));
    }
    document.body.setAttribute('data-kit-slides', '');
    art.setAttribute('data-slides', String(secs.length));
    nav = document.createElement('nav');
    nav.className = 'kit-nav';
    nav.setAttribute('aria-label', 'Steps');
    navPrev = button('Back', 'Previous step', -1);
    navNext = button('Next', 'Next step', 1);
    navCount = document.createElement('span');
    navCount.className = 'kit-nav-count';
    navCount.setAttribute('aria-live', 'polite');
    nav.appendChild(navPrev);
    nav.appendChild(navCount);
    nav.appendChild(navNext);
    document.body.appendChild(nav);
    showSlide(0, true);
    var sx = null;
    document.addEventListener('touchstart', function (e) {
      var t = e.touches && e.touches[0];
      sx = t ? { x: t.clientX, y: t.clientY } : null;
    }, { passive: true });
    document.addEventListener('touchend', function (e) {
      var t = e.changedTouches && e.changedTouches[0];
      var s = sx;
      sx = null;
      if (!s || !t) return;
      var dx = t.clientX - s.x;
      var dy = t.clientY - s.y;
      if (Math.abs(dx) > 50 && Math.abs(dx) > 1.5 * Math.abs(dy)) stepBy(dx < 0 ? 1 : -1);
    }, { passive: true });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowRight') stepBy(1);
      else if (e.key === 'ArrowLeft') stepBy(-1);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initSlides);
  else initSlides();
  function goto(id, instant) {
    var el = document.getElementById(id);
    if (!isAnchor(el)) { send({ t: 'miss', id: id }); return; }
    var stepped = !!document.querySelector('article [data-step]');
    var sections = Array.prototype.slice.call(document.querySelectorAll('article > section'));
    var k = stepOf(el, stepped, sections);
    var all = document.querySelectorAll('article > section[id], [data-anchor][id]');
    for (var i = 0; i < all.length; i++) {
      var a = all[i];
      if (a === el) { a.setAttribute('data-state', 'current'); continue; }
      var s = stepOf(a, stepped, sections);
      if (s < k) a.setAttribute('data-state', 'done');
      else if (s > k) a.setAttribute('data-state', 'todo');
      else a.removeAttribute('data-state');
    }
    var art = article();
    if (art) art.setAttribute('data-step-now', String(k));
    if (slideSecs) {
      var home = el.closest('article > section');
      var at = home ? slideSecs.indexOf(home) : -1;
      if (at >= 0) showSlide(at, instant);
      if (el === home) { window.scrollTo(0, 0); return; }
    }
    if (Date.now() - lastManual < HOLD_MS) return;
    var top = el.getBoundingClientRect().top + (window.scrollY || 0) - OFFSET_PX;
    window.scrollTo({ top: Math.max(0, top), behavior: (instant || reduced()) ? 'auto' : 'smooth' });
  }
  // the host forwards arrows it saw while focus was outside this frame
  on.step = function (d) { if (d.d === 1 || d.d === -1) stepBy(d.d); };
  on.cue = function (d) {
    if (typeof d.id === 'string' && ID.test(d.id)) goto(d.id, d.instant === true);
  };
`;

/**
 * The reporter (design §6.5): pointing back. Part of the kit, so never left
 * to the page.
 *
 * - A tap or click (`pointerup` within a few pixels of its `pointerdown`)
 *   reports the nearest anchor holding it, `how: "tap"`.
 * - A selection, settled for 400 ms and not empty, reports the nearest
 *   anchor holding all of it, `how: "select"`.
 * - Both only from trusted events: a synthetic event dispatched in the
 *   document reports nothing.
 * - The pointed anchor carries `data-pointed` until the host sends
 *   `point-clear`.
 * - Once ready, an `IntersectionObserver` reports `view` when the anchor
 *   nearest the top of the viewport changes.
 *
 * Hover is not reported: it fires constantly and means nothing on a phone.
 */
const KIT_REPORTER = String.raw`
  var MOVE_PX = 8;
  var SETTLE_MS = 400;
  var pointed = null;
  var down = null;
  function anchorOf(node) {
    var el = node && (node.nodeType === 1 ? node : node.parentElement);
    while (el && el !== document.documentElement) {
      if (isAnchor(el)) return el;
      el = el.parentElement;
    }
    return null;
  }
  function point(el, how) {
    if (pointed && pointed !== el) pointed.removeAttribute('data-pointed');
    pointed = el;
    el.setAttribute('data-pointed', '');
    send({ t: 'point', id: el.id, how: how });
  }
  document.addEventListener('pointerdown', function (e) {
    down = e.isTrusted ? { x: e.clientX, y: e.clientY } : null;
  }, true);
  document.addEventListener('pointerup', function (e) {
    var start = down;
    down = null;
    if (!e.isTrusted || !start) return;
    if (Math.abs(e.clientX - start.x) + Math.abs(e.clientY - start.y) > MOVE_PX) return;
    var a = anchorOf(e.target);
    if (a) point(a, 'tap');
  }, true);
  var settle = null;
  document.addEventListener('selectionchange', function (e) {
    if (!e.isTrusted) return;
    clearTimeout(settle);
    settle = setTimeout(function () {
      var sel = window.getSelection();
      if (!sel || sel.isCollapsed || !sel.rangeCount || !String(sel).trim()) return;
      var a = anchorOf(sel.getRangeAt(0).commonAncestorContainer);
      if (a) point(a, 'select');
    }, SETTLE_MS);
  });
  // a theme change: the host's new token block replaces the old one in place
  on.theme = function (d) {
    var el = document.getElementById('vori-tokens');
    if (el && typeof d.css === 'string' && d.css.indexOf(':root') === 0) el.textContent = d.css;
  };
  on['point-clear'] = function () {
    if (pointed) pointed.removeAttribute('data-pointed');
    pointed = null;
  };

  whenReady.push(function () {
    if (!('IntersectionObserver' in window)) return;
    var shown = {};
    var last = null;
    var queued = false;
    function nearest() {
      queued = false;
      var best = null, dist = Infinity;
      for (var id in shown) {
        var d = Math.abs(shown[id].getBoundingClientRect().top);
        if (d < dist) { dist = d; best = id; }
      }
      if (best && best !== last) { last = best; send({ t: 'view', id: best }); }
    }
    var io = new IntersectionObserver(function (entries) {
      for (var i = 0; i < entries.length; i++) {
        var en = entries[i];
        if (en.isIntersecting) shown[en.target.id] = en.target;
        else delete shown[en.target.id];
      }
      nearest();
    });
    // which visible anchor is nearest the top also changes with no anchor
    // entering or leaving: look again as the scroll moves, once a frame
    window.addEventListener('scroll', function () {
      if (queued) return;
      queued = true;
      requestAnimationFrame(nearest);
    }, { passive: true });
    var all = document.querySelectorAll('article > section[id], [data-anchor][id]');
    for (var j = 0; j < all.length; j++) if (isAnchor(all[j])) io.observe(all[j]);
  });
`;

/** How long a hand scroll holds the kit's own scrolling off, and how far
 *  below the frame's top edge an anchor lands. Mirrors of the kit's own
 *  constants, for the tests. */
export const GOTO_HOLD_MS = 3000;
export const GOTO_OFFSET_PX = 24;

/** The parts of the kit that act on the page, each a body run inside the
 *  core's closure with `on`, `send`, `report` and `ID` in scope. */
const KIT_PARTS: string[] = [KIT_GOTO, KIT_REPORTER];

function kitScript(parts: string[]): string {
  return `(function () {${KIT_CORE}${parts.map((p) => `\n  try {${p}\n  } catch (err) { report(err); }`).join('')}\n})();`;
}

/** The whole script the frame runs. */
export const KIT_JS = kitScript(KIT_PARTS);
