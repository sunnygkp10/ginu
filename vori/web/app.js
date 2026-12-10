/* vori/web/app.js — the vori browser client.
   One store keyed by slice name; render(slice) re-renders only components
   bound to that slice (bindings per design section 1i). No framework. */
(function () {
  'use strict';

  const qs = new URLSearchParams(location.search);
  const FIX = qs.get('fixtures') === '1';

  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clamp01 = v => Math.max(0, Math.min(1, +v || 0));

  // ---------- svg bits -----------------------------------------------------
  const IC = {
    dash: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><rect x="1" y="1" width="5" height="5" rx="1"/><rect x="8" y="1" width="5" height="5" rx="1"/><rect x="1" y="8" width="5" height="5" rx="1"/><rect x="8" y="8" width="5" height="5" rx="1"/></svg>',
    agents: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><circle cx="4.5" cy="4.5" r="2"/><circle cx="10.2" cy="5.3" r="1.6"/><path d="M1 12.5c0-2.2 1.6-3.8 3.5-3.8s3.5 1.6 3.5 3.8"/><path d="M9.4 12.5c0-1.8 1-3 2.4-3 .9 0 1.6.4 2 1"/></svg>',
    memory: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><ellipse cx="7" cy="3" rx="5" ry="1.8"/><path d="M2 3v8c0 1 2.2 1.8 5 1.8s5-.8 5-1.8V3"/><path d="M2 7c0 1 2.2 1.8 5 1.8S12 8 12 7"/></svg>',
    settings: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><line x1="1" y1="4" x2="13" y2="4"/><circle cx="5" cy="4" r="1.7"/><line x1="1" y1="10" x2="13" y2="10"/><circle cx="9.5" cy="10" r="1.7"/></svg>',
    skills: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round"><path d="M7 1.2 8.6 5.4 12.8 7 8.6 8.6 7 12.8 5.4 8.6 1.2 7 5.4 5.4Z"/></svg>',
    routines: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><circle cx="7" cy="7" r="5.5"/><path d="M7 4v3.2L9 9"/></svg>',
    about: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><circle cx="7" cy="7" r="5.5"/><line x1="7" y1="6.2" x2="7" y2="10"/><line x1="7" y1="3.8" x2="7" y2="4.6"/></svg>',
    mic: '<svg width="13" height="15" viewBox="0 0 14 16" fill="none" stroke="currentColor"><rect x="4.5" y="0.5" width="5" height="9" rx="2.5"/><path d="M1.5 7.5c0 3 2.4 5 5.5 5s5.5-2 5.5-5"/><line x1="7" y1="12.5" x2="7" y2="15.5"/></svg>',
    micOff: '<svg width="13" height="15" viewBox="0 0 14 16" fill="none" stroke="currentColor"><rect x="4.5" y="0.5" width="5" height="9" rx="2.5"/><path d="M1.5 7.5c0 3 2.4 5 5.5 5s5.5-2 5.5-5"/><line x1="7" y1="12.5" x2="7" y2="15.5"/><line x1="1" y1="1" x2="13" y2="15"/></svg>',
    spk: '<svg width="15" height="13" viewBox="0 0 16 14"><path d="M1 5h3l4-4v12l-4-4H1z" fill="currentColor"/><path d="M11 4c1.4 1.6 1.4 4.4 0 6" fill="none" stroke="currentColor"/><path d="M13 2c2.4 2.6 2.4 7.4 0 10" fill="none" stroke="currentColor"/></svg>',
    spkOff: '<svg width="15" height="13" viewBox="0 0 16 14"><path d="M1 5h3l4-4v12l-4-4H1z" fill="currentColor"/><line x1="10" y1="4" x2="15" y2="10" stroke="currentColor"/><line x1="15" y1="4" x2="10" y2="10" stroke="currentColor"/></svg>',
    chat: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.2"><path d="M1.5 2.5h11v7h-6l-3 3v-3h-2z"/></svg>',
  };
  const LOGO_PRE = '<pre class="rg-logo"><span class="t3">▛▀▀▀▀▀▜</span>\n<span class="t3">▌ </span><span class="green">◉‿◉</span><span class="t3"> ▐</span>\n<span class="t3">▙▄▄▄▄▄▟</span>\n<span class="green">▃▅█▇█▅▃</span>\n<span class="azure">v o r i</span></pre>';

  // ---------- view state (localStorage, dead-reference tolerant) ----------
  const VKEY = 'vori.view';
  const view = loadView();
  function loadView() {
    const d = {
      navCollapsed: false, viewMode: 'grid', density: 4, theme: 'dark',
      agentsTab: 'live', pillPos: null, chatOpen: false,
      lastRoute: 'dashboard', scratchAgent: null,
    };
    try {
      const raw = JSON.parse(localStorage.getItem(VKEY) || '{}');
      for (const k in d) if (k in raw) d[k] = raw[k];   // unknown keys ignored
    } catch (e) { /* poisoned storage restores nothing */ }
    d.navCollapsed = d.navCollapsed === true;
    d.chatOpen = d.chatOpen === true;
    if (typeof d.scratchAgent !== 'string') d.scratchAgent = null;
    if (![2, 4, 6].includes(d.density)) d.density = 4;
    if (!['grid', 'list'].includes(d.viewMode)) d.viewMode = 'grid';
    if (!['dark', 'light', 'system'].includes(d.theme)) d.theme = 'dark';
    if (!['live', 'archived'].includes(d.agentsTab)) d.agentsTab = 'live';
    if (typeof d.lastRoute !== 'string') d.lastRoute = 'dashboard';
    if (d.pillPos && (typeof d.pillPos.x !== 'number' || typeof d.pillPos.y !== 'number')) d.pillPos = null;
    return d;
  }
  function saveView() { try { localStorage.setItem(VKEY, JSON.stringify(view)); } catch (e) {} }

  function applyTheme() {
    const sysLight = matchMedia('(prefers-color-scheme: light)').matches;
    const t = view.theme === 'system' ? (sysLight ? 'light' : 'dark') : view.theme;
    document.documentElement.dataset.theme = t;
  }
  matchMedia('(prefers-color-scheme: light)').addEventListener('change', applyTheme);

  // ---------- store --------------------------------------------------------
  const S = { state: {}, versions: {}, subsGlobal: {}, subsRoute: {} };
  function bindG(slice, fn) { (S.subsGlobal[slice] = S.subsGlobal[slice] || []).push(fn); }
  function bindR(slice, fn) { (S.subsRoute[slice] = S.subsRoute[slice] || []).push(fn); }
  function render(slice) {
    const run = fn => { try { fn(S.state[slice]); } catch (e) { console.error('render(' + slice + ')', e); } };
    (S.subsGlobal[slice] || []).forEach(run);
    (S.subsRoute[slice] || []).forEach(run);
  }
  function applyPatch(slice, data, version) {
    S.state[slice] = data;
    if (version != null) S.versions[slice] = version;
    render(slice);
  }
  const slice = name => S.state[name] || {};

  // ---------- the engine's key (vori/state/launch_key.py) -------------------
  let engineKey = '', keyCode = '', keyAsked = false;
  const keyLink = /^#code=([\w-]+)$/.exec(location.hash);
  if (keyLink) {
    keyCode = keyLink[1];
    history.replaceState(null, '', location.pathname + location.search);
  }
  async function askKey(verb, body) {
    const r = await fetch('/key/' + verb, { method: 'POST', body: JSON.stringify(body) });
    return r.ok ? r.json() : null;
  }
  async function renewKey() {
    let got = null;
    if (keyCode) {
      got = await askKey('claim', { code: keyCode });
      keyCode = '';
      if (got) localStorage.setItem('vori.enginePass', JSON.stringify({ id: got.id, secret: got.secret }));
    }
    const held = JSON.parse(localStorage.getItem('vori.enginePass') || 'null');
    const asked = got ? null : await askKey('nonce', {});
    if (asked && held) {
      const bytes = t => new TextEncoder().encode(t);
      const k = await crypto.subtle.importKey('raw', bytes(held.secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
      const sig = new Uint8Array(await crypto.subtle.sign('HMAC', k, bytes(asked.nonce)));
      const mac = Array.from(sig, b => b.toString(16).padStart(2, '0')).join('');
      got = await askKey('resume', { id: held.id, nonce: asked.nonce, mac });
    }
    if (got) engineKey = got.key;
    else if (asked && !keyAsked && !document.hidden) {
      keyAsked = true;
      await askKey('open', { path: location.pathname + location.search });
    }
  }

  // ---------- websocket ----------------------------------------------------
  let ws = null, backoff = 500, wsState = FIX ? 'open' : 'closed';
  function connectWS() {
    // Served by the state server → talk to whoever served us (the normal
    // case, and what the remote data-channel bridge will emulate). A ?port=
    // override and the 8765 default exist for file:// development only.
    let url;
    if (location.protocol.startsWith('http') && !qs.get('port')) {
      url = (location.protocol === 'https:' ? 'wss://' : 'ws://')
            + location.host + '/ws';
    } else {
      url = 'ws://127.0.0.1:' + (qs.get('port') || '8765') + '/ws';
    }
    let opened = false;
    try { ws = new WebSocket(url + (engineKey ? '?key=' + engineKey : '')); }
    catch (e) { retryWS(); return; }
    ws.onopen = () => {
      opened = true;
      backoff = 500; wsState = 'open';
      ws.send(JSON.stringify({ type: 'have', versions: S.versions }));
      render('session');
    };
    ws.onmessage = e => { try { handleMsg(JSON.parse(e.data)); } catch (err) { console.error(err); } };
    ws.onclose = () => {
      wsState = 'closed'; render('session'); retryWS();
      if (!opened) renewKey().catch(() => {});
    };
    ws.onerror = () => { try { ws.close(); } catch (e) {} };
  }
  function retryWS() {
    setTimeout(connectWS, backoff);
    backoff = Math.min(backoff * 2, 8000);
  }
  function handleMsg(m) {
    if (m.type === 'hello') {
      for (const k in (m.state || {})) applyPatch(k, m.state[k], (m.root || {})[k]);
    } else if (m.type === 'patch') {
      applyPatch(m.slice, m.data, m.version);
    } else if (m.type === 'stream') {
      if (m.kind === 'level') onLevel(m.payload || {});
      else if (m.kind === 'tail') onTail(m.payload || {});
      else if (m.kind === 'line') onLine(m.payload || {});
    } else if (m.type === 'ack') {
      if (!m.ok) {
        toast('✕ ' + m.act + ' failed' + (m.why ? ' — ' + m.why : ''), true);
        if (m.act === 'review_open' && rev && rev.loading) { rev = null; renderRoute(); }
      }
      if (m.ok && m.act === 'review_open' && m.rid === 'rev-open') reviewOpened(m.data || {});
      if (m.ok && m.act === 'review_file' && m.rid === 'rev-file' && rev && m.data) {
        rev.texts[m.data.path] = { kind: m.data.kind, text: m.data.text };
        fillReviewPane();
      }
      if (m.ok && m.act === 'memory_read' && Array.isArray(m.data) && m.rid) {
        // live-mode reader: file lines arrive as ack data, keyed by name
        memServerEntries[m.rid] = m.data.map(function (t, i) {
          return { line: i + 1, text: t };
        });
        if (typeof fillMemEntries === 'function') fillMemEntries();
      }
      if (m.ok && (m.act === 'memory_delete' || m.act === 'memory_add')) {
        // re-read the file so the reader reflects the change
        if (memSel) act('memory_read', { name: memSel, rid: memSel });
      }
    }
  }
  const memServerEntries = {};
  function act(name, params) {
    params = params || {};
    if (FIX) { fixtureAct(name, params); return; }
    if (ws && ws.readyState === 1) ws.send(JSON.stringify(Object.assign({ type: 'act', act: name }, params)));
  }

  function onTail(p) {
    const ag = (slice('agents').agents || {})[p.label];
    if (!ag) return;
    ag.tail = (ag.tail || []).concat([p.line]).slice(-200);
    ag.updated_at = Date.now() / 1000;
    render('agents');
  }
  function onLine(p) {
    const c = slice('conversation');
    const ln = { kind: p.kind || 'system', text: p.text || '' };
    if (p.component) ln.component = p.component;
    c.lines = (c.lines || []).concat([ln]);
    render('conversation');
  }

  // ---------- ambient (face + meter, amplitude-driven) --------------------
  const level = { activity: 'idle', buf: new Array(28).fill(0) };
  // Real RMS off the mic or the TTS output rarely clears ~0.15-0.2 even when
  // loud — a laptop mic at arm's length, Kokoro's own headroom — so a plain
  // linear map spends nearly the whole bar on the gap between silence and an
  // ordinary voice and never shows movement. dB compresses that the way any
  // VU meter does: floor is near-silence, ceiling is a loud voice, and most
  // of the bar's travel lands in the range speech actually lives in. Values
  // calibrated against a live capture (vori/web/app.js state/48): mic RMS
  // measured 0.0001 (room) to 0.17 (speech) in one session.
  const LEVEL_FLOOR_DB = -55, LEVEL_CEIL_DB = -8;
  function levelToScale(amp) {
    if (!(amp > 0)) return 0;
    const db = 20 * Math.log10(amp);
    return clamp01((db - LEVEL_FLOOR_DB) / (LEVEL_CEIL_DB - LEVEL_FLOOR_DB));
  }
  function onLevel(p) {
    level.activity = p.activity || 'idle';
    const amp = level.activity === 'speaking' ? p.out : p.in;
    level.buf.push(levelToScale(amp)); level.buf.shift();
    updateAmbient();
    // The word-clock crawl (state/48) rides the same 12 Hz feed as the meter
    // — `spoken` is seconds into the sentence currently playing, straight
    // from mouth.py's playback_position, the same value ui.py's live region
    // pulls at repaint time. Not on the conversation slice's own patches:
    // those land once per sentence, not once per word.
    lastSpokenElapsed = level.activity === 'speaking' ? p.spoken : null;
    syncKaraoke();
    paintKaraoke();
  }
  const FACE = {
    listening: ['◉‿◉', 'green', 'listening'],
    thinking: ['◕‿◕', 'amber', 'thinking'],
    speaking: ['◒○◒', 'azure', 'speaking'],
    muted: ['✕‿✕', 'red', 'named-only'],
  };
  function faceState() {
    const s = slice('session');
    if (s.activity === 'muted' || s.mic_attention === 'text') return 'muted';
    const a = level.activity !== 'idle' ? level.activity : (s.activity || 'listening');
    if (a === 'speaking') return 'speaking';
    if (a === 'thinking' || a === 'tool') return 'thinking';
    return 'listening';
  }
  function meterState() {
    const fs = faceState();
    if (fs === 'muted') return 'idle';
    const a = level.activity;
    if (a === 'hearing') return 'user';
    if (a === 'speaking') return 'vori';
    if (a === 'thinking' || a === 'tool' || fs === 'thinking') return 'think';
    return 'idle';
  }
  const MUTE_HINT = 'still answers to its name — everything else goes unheard';
  function updateAmbient() {
    const F = FACE[faceState()];
    const muted = faceState() === 'muted';
    $$('.js-face').forEach(el => { el.textContent = F[0]; el.dataset.tone = F[1]; });
    $$('.js-facestatus').forEach(el => { el.textContent = F[2]; el.dataset.tone = F[1]; });
    $$('.js-mutehint').forEach(el => { el.textContent = muted ? MUTE_HINT : ''; });
    const ms = meterState();
    $$('.js-meter').forEach(m => {
      m.dataset.state = ms;
      if (ms === 'user' || ms === 'vori') {
        const bars = m.__bars || (m.__bars = $$('.m-bars i', m));
        const off = level.buf.length - bars.length;
        for (let i = 0; i < bars.length; i++) {
          const v = level.buf[Math.max(0, off + i)] || 0;
          bars[i].style.transform = 'scaleY(' + Math.max(0.08, v).toFixed(3) + ')';
        }
      }
    });
    const pill = $('#pill');
    if (pill) pill.classList.toggle('muted', faceState() === 'muted');
  }
  function meterHTML(n) {
    let bars = '';
    for (let i = 0; i < n; i++) bars += '<i></i>';
    return '<div class="meter js-meter" data-state="idle"><div class="m-line"></div><div class="m-sweep"></div><div class="m-bars">' + bars + '</div></div>';
  }

  // ---------- formatting ---------------------------------------------------
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const pad2 = n => String(n).padStart(2, '0');
  function fmtClock(s) {
    s = Math.max(0, Math.floor(s));
    return Math.floor(s / 3600) + ':' + pad2(Math.floor(s / 60) % 60) + ':' + pad2(s % 60);
  }
  const fmtMS = s => pad2(Math.floor(Math.max(0, s) / 60)) + ':' + pad2(Math.floor(Math.max(0, s)) % 60);
  function fmtAgo(sec) {
    sec = Math.max(0, Math.floor(sec));
    if (sec < 60) return sec + 's';
    if (sec < 3600) return Math.floor(sec / 60) + 'm';
    return Math.floor(sec / 3600) + 'h';
  }
  function fmtRun(fromTs) {
    const s = Math.max(0, Date.now() / 1000 - fromTs);
    if (s < 3600) return Math.max(1, Math.floor(s / 60)) + 'm';
    return Math.floor(s / 3600) + 'h ' + pad2(Math.floor(s / 60) % 60) + 'm';
  }
  const fmtTime = ts => { const d = new Date(ts * 1000); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()); };
  function fmtSpan(a, b) {
    const d = new Date(a * 1000);
    return MONTHS[d.getMonth()] + ' ' + d.getDate() + ', ' + fmtTime(a) + ' → ' + fmtTime(b);
  }
  function greeting() {
    const h = new Date().getHours();
    return h < 5 ? 'Good night' : h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening';
  }
  function profileName() {
    const f = (slice('profile').fields || []).find(x => x.key === 'name');
    return f ? f.value : '';
  }
  function tailLineHTML(l) {
    const t = esc(l);
    let cls = 'tl-say';
    if (l.startsWith('⟩')) cls = 'tl-tool';
    else if (l.startsWith('✓')) cls = 'tl-done';
    return '<div class="' + cls + '">' +
      t.replace(/\+(\d+)/g, '<span class="tl-plus">+$1</span>')
       .replace(/−(\d+)/g, '<span class="tl-minus">−$1</span>') + '</div>';
  }

  // ---------- clocks (1 s tick, no re-render) -----------------------------
  let sessAnchor = null, remoteAnchor = null;
  function noteSession(s) {
    if (!s) return;
    if (!sessAnchor || sessAnchor.dur !== s.duration_s) sessAnchor = { dur: s.duration_s || 0, at: Date.now() };
    const rs = (s.remote || {}).remaining_s || 0;
    if (!remoteAnchor || remoteAnchor.dur !== rs) remoteAnchor = { dur: rs, at: Date.now() };
  }
  function sessNow() { return sessAnchor ? sessAnchor.dur + (Date.now() - sessAnchor.at) / 1000 : 0; }
  function remoteNow() { return remoteAnchor ? Math.max(0, remoteAnchor.dur - (Date.now() - remoteAnchor.at) / 1000) : 0; }
  function tick() {
    $$('.js-sessclock').forEach(el => { el.textContent = fmtClock(sessNow()); });
    $$('.js-remoteclock').forEach(el => { el.textContent = fmtClock(remoteNow()); });
    $$('.js-ago').forEach(el => { el.textContent = fmtAgo(Date.now() / 1000 - (+el.dataset.at || 0)); });
    $$('.js-exp').forEach(el => {
      const left = (+el.dataset.exp || 0) - Date.now() / 1000;
      el.textContent = left <= 0 ? 'expired' : 'expires ' + fmtMS(left);
    });
  }

  // ---------- toasts -------------------------------------------------------
  function toast(msg, isErr) {
    const box = $('#toasts');
    const el = document.createElement('div');
    el.className = 'toast' + (isErr ? ' err' : '');
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.classList.add('bye'), 2600);
    setTimeout(() => el.remove(), 3100);
  }

  // ---------- routing ------------------------------------------------------
  function routeFromHash() {
    const h = (location.hash || '').replace(/^#\/?/, '');
    if (!h) return { name: 'dashboard' };
    if (h === 'dashboard' || h === 'agents' || h === 'memory' || h === 'settings') return { name: h };
    if (h.startsWith('agent/')) return { name: 'agent', label: decodeURIComponent(h.slice(6)) };
    if (h === 'skills' || h === 'routines' || h === 'about') return { name: h };
    return { name: 'dashboard' };
  }
  function go(route) {
    if (location.hash === '#/' + route) renderRoute();
    else location.hash = '#/' + route;
  }
  window.addEventListener('hashchange', renderRoute);

  const remoteRoutes = ['connect', 'loading', 'remote', 'dropped'];
  let rgState = null;

  function renderRoute() {
    const forced = qs.get('route');
    if (forced && remoteRoutes.includes(forced)) {
      if (!rgState) rgState = forced;
      renderRemoteGate();
      return;
    }
    const r = routeFromHash();
    view.lastRoute = r.name === 'agent' ? 'agent/' + r.label : r.name;
    saveView();
    S.subsRoute = {};
    act('navigate_report', { view: view.lastRoute });
    const app = $('#app');
    app.dataset.route = r.name;
    const scratchOn = r.name === 'dashboard' && (!!rev || !!liveScratchAgent());
    app.classList.toggle('scratch-open', scratchOn);
    syncNavChrome(r.name);
    // pill lives on every page but the plain dashboard (which docks the full card)
    $('#pill').hidden = (r.name === 'dashboard' && !scratchOn);
    if (r.name === 'dashboard') renderDashboard();
    else if (r.name === 'agents') renderAgents();
    else if (r.name === 'agent') renderAgentDetail(r.label);
    else if (r.name === 'memory') renderMemory();
    else if (r.name === 'settings') renderSettings();
    else if (r.name === 'skills') renderSoon('Skills', '◕‿◕', 'Installed capabilities — browse and activate.');
    else if (r.name === 'routines') renderSoon('Routines', '◉◡◉', 'Procedures Ginu learned from you, voice-invokable.');
    else if (r.name === 'about') renderAbout();
    updateAmbient();
    tick();
  }
  function liveScratchAgent() {
    if (!view.scratchAgent) return null;
    const ag = (slice('agents').agents || {})[view.scratchAgent];
    if (!ag) { view.scratchAgent = null; saveView(); return null; }  // dead ref → falls back
    return view.scratchAgent;
  }

  // ---------- nav ----------------------------------------------------------
  function buildNav() {
    const nav = $('#nav');
    nav.innerHTML =
      '<button class="nav-brand" data-cmd="nav" data-route="dashboard"><span class="face" data-tone="green">◉‿◉</span><span class="word">Ginu</span></button>' +
      '<div class="nav-items">' +
      navItem('dashboard', IC.dash, 'Dashboard') +
      navItem('agents', IC.agents, 'Agents', '<span class="nav-badge js-attbadge">0</span>') +
      navItem('memory', IC.memory, 'Memory') +
      navItem('settings', IC.settings, 'Settings') +
      '<div class="nav-item soon"><span class="ic">' + IC.skills + '</span><span class="lbl">Skills</span><span class="nav-soon">soon</span></div>' +
      '<div class="nav-item soon"><span class="ic">' + IC.routines + '</span><span class="lbl">Routines</span><span class="nav-soon">soon</span></div>' +
      navItem('about', IC.about, 'About Ginu') +
      '</div>' +
      '<div class="nav-foot">' +
      '<span class="conn js-conn" data-state="local"><span class="dot">●</span><span class="conn-text">local socket</span></span>' +
      '<button class="nav-collapse" data-cmd="collapse">⟨ collapse</button>' +
      '</div>';
    syncNavChrome(routeFromHash().name);
  }
  function navItem(route, ic, lbl, extra) {
    return '<button class="nav-item" data-cmd="nav" data-route="' + route + '">' +
      '<span class="ic">' + ic + '</span><span class="lbl">' + lbl + '</span>' + (extra || '') + '</button>';
  }
  function syncNavChrome(active) {
    $('#app').classList.toggle('nav-collapsed', !!view.navCollapsed);
    $$('#nav .nav-item[data-route]').forEach(el =>
      el.classList.toggle('active', el.dataset.route === active || (active === 'agent' && el.dataset.route === 'agents')));
    const c = $('#nav .nav-collapse');
    if (c) c.textContent = view.navCollapsed ? '⟩' : '⟨ collapse';
  }
  function fillNavGlobals() {
    const n = (slice('attention').queue || []).length;
    $$('.js-attbadge').forEach(el => { el.textContent = n; el.style.display = n ? '' : 'none'; });
    const s = slice('session');
    const conn = $('.js-conn');
    if (conn) {
      let st = 'local', html = '<span class="dot">●</span><span class="conn-text">local socket</span>';
      if (!FIX && wsState !== 'open') {
        st = 'dropped'; html = '<span class="dot">◌</span><span class="conn-text">dropped — retrying</span>';
      } else if (s.transport === 'remote') {
        st = 'remote'; html = '<span class="dot">◍</span><span class="conn-text">remote · <span class="js-remoteclock"></span> left</span>';
      }
      conn.dataset.state = st; conn.innerHTML = html;
    }
  }

  // ---------- karaoke (word-clock highlight, mirrors ui.py's _boundary) ---
  // Latched forward only, and driven by real per-word timings mouth.py
  // measures off Kokoro's own duration predictor (`speaking.cues`) — never
  // an estimated chars/sec crawl, which drifts. `lastSpokenElapsed` is set
  // by onLevel from the same feed the meter uses. A cut mid-sentence (the
  // interruption case) simply stops the elapsed clock arriving — the crawl
  // freezes wherever it had reached rather than running on, and the whole
  // live block disappears once `speaking.text` clears, same as the terminal.
  const karaoke = { text: '', chars: 0, lastElapsed: null };
  let lastSpokenElapsed = null;
  function syncKaraoke() {
    const sp = slice('conversation').speaking || {};
    const text = sp.text || '';
    // Usually a new sentence means new text, which is reset enough on its
    // own — but two sentences (even in different turns) can be
    // byte-identical (a repeated "Got it."), and the state layer has no
    // separate "a new one just started" signal to read. Two proxies for
    // that: elapsed time running backwards for the same text — playback of
    // a new item always starts near zero, and mouth.py resets it even
    // between same-turn sentences where `speaking` never dips empty — and
    // elapsed going from absent to present at all, which covers the gap
    // between turns that the mid-turn case doesn't have.
    const justStarted = lastSpokenElapsed != null && karaoke.lastElapsed == null;
    const restarted = text === karaoke.text && lastSpokenElapsed != null &&
      karaoke.lastElapsed != null && lastSpokenElapsed < karaoke.lastElapsed - 0.05;
    if (text !== karaoke.text || justStarted || restarted) { karaoke.text = text; karaoke.chars = 0; }
    karaoke.lastElapsed = lastSpokenElapsed;
    if (!karaoke.text) return;
    const cues = sp.cues || [];
    if (!cues.length) { karaoke.chars = karaoke.text.length; return; }  // no clock: light whole line, same fallback ui.py takes
    if (lastSpokenElapsed == null) return;
    for (const cue of cues) {
      if (cue[0] > lastSpokenElapsed) break;
      if (cue[1] > karaoke.chars) karaoke.chars = cue[1];
    }
  }
  function paintKaraoke() {
    const said = $('#karaoke-said'), rest = $('#karaoke-rest');
    if (!said || !rest) return;
    said.textContent = karaoke.text.slice(0, karaoke.chars);
    rest.textContent = karaoke.text.slice(karaoke.chars);
  }

  // ---------- conversation renderer (shared: dashboard, scratchpad chat) --
  function convHTML(c, compact) {
    c = c || {};
    const out = [];
    for (const ln of (c.lines || [])) {
      if (ln.kind === 'you') out.push(youBubble('you · voice', ln.text, ''));
      else if (ln.kind === 'barge') out.push(youBubble('you · barge-in', ln.text, 'barge'));
      else if (ln.component && ln.component.type === 'diagram') out.push(diagramBubble(ln.component));
      else if (ln.kind === 'claude') out.push(voriBubble('Ginu', ln.text, '◉‿◉'));
      else if (ln.kind === 'event') out.push('<div class="c-event"><span>◆</span>event — ' + esc(ln.text) + '</div>');
      else out.push('<div class="c-system">system — ' + esc(ln.text) + '</div>');
    }
    if (c.speaking && c.speaking.text) {
      syncKaraoke();
      const t = karaoke.text, n = karaoke.chars;
      out.push('<div class="c-vori"><span class="c-avatar">◒○◒</span><div class="c-col">' +
        '<span class="c-label">Ginu · speaking</span><div class="c-text">' +
        '<span class="karaoke-said" id="karaoke-said">' + esc(t.slice(0, n)) + '</span>' +
        '<span class="karaoke-rest" id="karaoke-rest">' + esc(t.slice(n)) + '</span>' +
        '<span class="caret azure"></span></div></div></div>');
    }
    if ((c.pending || []).length) {
      out.push('<div class="c-queued">' + c.pending.map(p => '<span>queued · ' + esc(p) + '</span>').join('') + '</div>');
    }
    if (!compact && (c.turn_tools || []).length) {
      out.push('<div class="c-tools">' + c.turn_tools.map(t => '<span class="toolchip">⟩ tool — ' + esc(t) + '</span>').join('') + '</div>');
    }
    if (c.partial) {
      out.push('<div class="c-you partial"><span class="c-label">you · speaking now</span>' +
        '<div class="c-partial">' + esc(c.partial) + '<span class="caret amber"></span></div></div>');
    }
    return out.join('');
  }
  const youBubble = (label, text, cls) =>
    '<div class="c-you ' + cls + '"><span class="c-label">' + esc(label) + '</span><div class="c-bubble">' + esc(text) + '</div></div>';
  const voriBubble = (label, text, face) =>
    '<div class="c-vori"><span class="c-avatar">' + face + '</span><div class="c-col"><span class="c-label">' + esc(label) + '</span><div class="c-text">' + esc(text) + '</div></div></div>';
  // Real HTML/CSS boxes from the same `boxes` array the terminal draws as
  // ASCII (vori/components.py:_draw_flow) — same structure, a presentation
  // the browser can actually lay out, not a reflow of box-drawing glyphs.
  function diagramBubble(component) {
    const boxes = (component.boxes || []).slice(0, 4).map(String);
    if (!boxes.length) return '';
    const title = String(component.title || '');
    const flow = boxes.map((b, i) =>
      '<div class="cd-box">' + esc(b) + '</div>' +
      (i < boxes.length - 1 ? '<div class="cd-arrow">→</div>' : '')
    ).join('');
    return '<div class="c-vori c-vori-diagram"><span class="c-avatar">◉‿◉</span><div class="c-col">' +
      '<span class="c-label">Ginu' + (title ? ' · ' + esc(title) : '') + '</span>' +
      '<div class="c-diagram"><div class="cd-flow">' + flow + '</div></div>' +
      '</div></div>';
  }
  function fillConv(elId) {
    const el = $(elId); if (!el) return;
    el.innerHTML = convHTML(slice('conversation'));
    el.scrollTop = el.scrollHeight;
  }

  // ---------- dashboard ----------------------------------------------------
  function renderDashboard() {
    if (rev) { renderReview(); return; }
    const scratch = liveScratchAgent();
    if (scratch) { renderScratchpad(scratch); return; }
    $('#main').innerHTML =
      '<div class="dash">' +
      '<div class="dash-head"><div><span class="greet js-greet"></span><span class="modeline js-modeline"></span></div>' +
      '<div class="dh-tiles"><span><i>cpu</i><b class="js-cpu">—</b></span><span><i>mem</i><b class="js-mem">—</b></span><span><i>session</i><b class="js-sessclock">—</b></span></div></div>' +
      '<div class="dash-cards"><div id="perm-cards"></div><div class="card"><div class="card-title">ATTENTION QUEUE</div><div id="att-list"></div></div></div>' +
      '<div class="conv" id="dash-conv"></div>' +
      '<div class="type-row"><div class="type-box"><span class="pfx">⟩</span>' +
      '<input id="say-input" placeholder="Type to Ginu — same conversation, voice optional"></div>' +
      '<button class="btn btn-primary" data-cmd="say-send">Send</button></div>' +
      '<div class="voice-dock">' +
      '<span class="face js-face" style="font-size:20px">◉‿◉</span>' +
      '<div class="vd-status"><span class="word js-facestatus">listening</span><span class="vd-detail js-actdetail"></span>' +
      '<span class="mutehint js-mutehint"></span></div>' +
      meterHTML(26) +
      '<div class="vd-btns"><button class="iconbtn js-micbtn" data-cmd="mic" title="mic mute">' + IC.mic + '</button>' +
      '<button class="iconbtn js-spkbtn" data-cmd="speaker" title="speaker mute">' + IC.spk + '</button></div>' +
      '</div></div>';
    bindR('session', fillDashHead);
    bindR('permissions', fillPermCards);
    bindR('attention', fillAttention);
    bindR('conversation', () => fillConv('#dash-conv'));
    bindR('profile', fillDashHead);
    $('#say-input').addEventListener('keydown', e => { if (e.key === 'Enter') sendSay(); });
    fillDashHead(); fillPermCards(); fillAttention(); fillConv('#dash-conv');
  }
  function fillDashHead() {
    const s = slice('session');
    noteSession(s);
    const g = $('.js-greet');
    if (g) g.innerHTML = greeting() + ', <b>' + esc(profileName() || 'you') + '</b>';
    const m = $('.js-modeline');
    if (m) m.textContent = (s.mode || 'normal') + ' mode · ' + (s.permission_mode || '') + ' · ' + (s.model || '');
    const cpu = $('.js-cpu'); if (cpu) cpu.textContent = (s.cpu_pct != null ? s.cpu_pct.toFixed(1) : '—') + '%';
    const mem = $('.js-mem'); if (mem) mem.textContent = (s.mem_pct != null ? s.mem_pct.toFixed(1) : '—') + '%';
    const det = $('.js-actdetail'); if (det) det.textContent = s.activity_detail || '';
    syncMuteBtns(s);
    fillNavGlobals();
  }
  function syncMuteBtns(s) {
    const micOn = s.mic_attention === 'text' || s.activity === 'muted';
    $$('.js-micbtn').forEach(b => {
      b.classList.toggle('on', micOn);
      b.innerHTML = micOn ? IC.micOff : IC.mic;
      b.title = micOn ? 'named-only — ' + MUTE_HINT : 'mic mute';
    });
    $$('.js-spkbtn').forEach(b => { b.classList.toggle('on', !!s.speaker_muted); b.innerHTML = s.speaker_muted ? IC.spkOff : IC.spk; });
  }
  function fillPermCards() {
    const el = $('#perm-cards'); if (!el) return;
    const pend = slice('permissions').pending || [];
    if (!pend.length) {
      const att = slice('attention');
      const empty = !(att.queue || []).length;
      el.innerHTML = '<div class="perm-card"><div class="perm-empty"><span class="face" style="color:var(--t4)">◉‿◉</span>' +
        '<span class="l1">Nothing needs you</span>' +
        '<span class="l2">' + (empty
          ? 'attention.queue is empty · awaiting_answer: ' + !!att.awaiting_answer
          : 'no permission asks pending') + '</span></div></div>';
      return;
    }
    el.innerHTML = pend.map(p =>
      '<div class="perm-card' + (p.irreversible ? ' irrev' : '') + '">' +
      '<div class="pc-tag">' + (p.irreversible ? '<span class="red">▲ irreversible</span> <span>·</span> ' : '') +
      '<span>permission · asked <span class="js-ago" data-at="' + (+p.asked_at || 0) + '">…</span> ago</span></div>' +
      '<div class="pc-line"><span class="agent-link" data-cmd="open-scratch" data-agent="' + esc(p.agent) + '">' + esc(p.agent) + '</span> asks to <b>' + esc(p.obj) + '</b></div>' +
      (p.tool_input && p.tool_input.command ? '<div class="pc-cmd">$ ' + esc(p.tool_input.command) + '</div>' : '') +
      '<div class="pc-actions"><button class="btn btn-approve" data-cmd="approve" data-agent="' + esc(p.agent) + '">✓ Approve</button>' +
      '<button class="btn btn-decline" data-cmd="deny" data-agent="' + esc(p.agent) + '">✕ Decline</button>' +
      // The third option, only when the gate itself said this ask may become
      // standing. `can_always` is computed server-side by
      // permissions.can_always_allow and never re-derived here — a browser
      // that guesses would sooner or later offer a button the gate refuses.
      (p.can_always ? '<button class="btn btn-always" data-cmd="always" data-scope="tool" data-agent="' + esc(p.agent) + '"' +
        ' title="' + esc(p.tool || '') + ' only — no other tool, no other action">' +
        '∞ Always allow <span class="pc-only">' + esc(p.tool_label || p.tool || 'this tool') + '</span></button>' : '') +
      // The wider grant is a SEPARATE button with its own words. Two grants
      // of very different size must never share one control — the user has to be
      // able to see which one they are choosing.
      (p.can_always_server ? '<button class="btn btn-always btn-always-wide" data-cmd="always" data-scope="server" data-agent="' + esc(p.agent) + '"' +
        ' title="every tool the ' + esc(p.server || '') + ' server offers, including ones it has not used yet">' +
        '∞ Always allow <b>all ' + esc(p.server || '') + '</b> tools</button>' : '') +
      '</div>' +
      // Scope, in words, next to the buttons that widen it. The one thing a
      // standing grant must never be is a surprise.
      (p.can_always ? '<div class="pc-scope">“Always allow” covers <b>' + esc(p.tool || '') +
        '</b> and nothing else' +
        (p.can_always_server ? '. “All ' + esc(p.server || '') + ' tools” covers <b>every tool that server offers, including ones it hasn’t used yet</b>' : '') +
        ' — every other permission still comes to you.</div>' : '') +
      '</div>'
    ).join('');
    tick();
  }
  function fillAttention() {
    const el = $('#att-list'); if (!el) return;
    const q = slice('attention').queue || [];
    if (!q.length) { el.innerHTML = '<div class="t4" style="font:400 12px/1.4 var(--sans)">empty</div>'; fillNavGlobals(); return; }
    el.innerHTML = q.map(item => {
      const band = item.priority >= 80 ? 'hi' : item.priority >= 20 ? 'mid' : 'low';
      const rowCls = band === 'hi' ? '' : band === 'mid' ? 'p-mid' : 'p-low';
      const clickable = item.tag && (slice('agents').agents || {})[item.tag];
      return '<div class="att-row ' + rowCls + '"' +
        (clickable ? ' style="cursor:pointer" data-cmd="open-scratch" data-agent="' + esc(item.tag) + '"' : '') + '>' +
        '<span class="att-pr ' + band + '">' + item.priority + '</span><span>' + esc(item.text) + '</span>' +
        (item.expires_at ? '<span class="att-exp js-exp" data-exp="' + (+item.expires_at) + '"></span>' : '') +
        '</div>';
    }).join('');
    fillNavGlobals(); tick();
  }
  function sendSay() {
    const inp = $('#say-input') || $('#rev-say') || $('#cw-say');
    if (!inp || !inp.value.trim()) return;
    act('say', { text: inp.value.trim() });
    inp.value = '';
  }

  // ---------- scratchpad (dashboard variant) ------------------------------
  function renderScratchpad(label) {
    $('#main').innerHTML =
      '<div class="scratch-wrap sp-open">' +
      '<div class="scratch-chat">' +
      '<div class="sc-head"><span class="ttl">Conversation</span><span class="sys js-loadmini"></span></div>' +
      '<div class="conv" id="dash-conv"></div>' +
      '<div class="chatbar"><span class="face js-face">◉‿◉</span>' + meterHTML(14) +
      '<button class="pbtn js-micbtn" data-cmd="mic" style="display:inline-flex;color:var(--t2)">' + IC.mic + '</button></div>' +
      '</div>' +
      '<div class="scratch-pane">' +
      '<div class="sp-head"><button class="sc-back" data-cmd="close-scratch">‹ chat</button>' +
      '<span class="sp-tag">scratchpad</span><span class="sp-name">agent · ' + esc(label) + '</span>' +
      '<span class="sp-meta js-spmeta"></span>' +
      '<button class="sp-close" data-cmd="close-scratch">✕ close</button></div>' +
      '<div class="sp-body"><div class="sp-summary js-spsum"></div>' +
      '<div class="tailbox" id="sp-tail"></div></div>' +
      '</div></div>';
    const fill = () => {
      const ag = (slice('agents').agents || {})[label];
      if (!ag) { view.scratchAgent = null; saveView(); renderRoute(); return; }
      const meta = $('.js-spmeta');
      if (meta) meta.textContent = (ag.worktree_path || '') + ' · base ' + (ag.base_branch || '');
      const sum = $('.js-spsum');
      if (sum) sum.innerHTML = '<span class="k">SUMMARY</span>' +
        esc(ag.summary || (ag.status === 'blocked' ? 'Blocked — ' + ag.question : 'No summary yet — the agent is still working.'));
      const tail = $('#sp-tail');
      if (tail) {
        const stick = tail.scrollTop + tail.clientHeight >= tail.scrollHeight - 8;
        tail.innerHTML = (ag.tail || []).map(tailLineHTML).join('');
        if (stick) tail.scrollTop = tail.scrollHeight;
      }
    };
    bindR('agents', fill);
    bindR('conversation', () => fillConv('#dash-conv'));
    bindR('session', () => {
      const s = slice('session'); noteSession(s); syncMuteBtns(s);
      const lm = $('.js-loadmini');
      if (lm) lm.textContent = 'cpu ' + (s.cpu_pct || 0).toFixed(1) + ' · mem ' + (s.mem_pct || 0).toFixed(1);
      fillNavGlobals();
    });
    fill(); fillConv('#dash-conv'); render('session');
  }

  // ---------- review mode (scratchpad variant, design 1d) ------------------
  // Review renders IN the scratchpad: chat stays left, the artifact takes the
  // right pane. On the phone there is no full review — a summary card with
  // Accept / Defer (design "PHONE 390 — review summary").
  let rev = null;  // {agent, loading, id, base_version, files, selection, rewritten, tab, texts, accepting, abandonArm}
  function openReview(agent) {
    rev = { agent: agent, loading: true, files: [], texts: {}, selection: null, rewritten: [], tab: null };
    view.scratchAgent = agent; saveView();
    act('review_open', { agent: agent, rid: 'rev-open' });
    go('dashboard'); renderRoute();
  }
  function reviewOpened(d) {
    if (!rev) return;
    rev.loading = false;
    rev.id = d.id;
    rev.agent = d.agent || rev.agent;
    rev.base_version = d.base_version;
    rev.files = d.files || [];
    rev.selection = d.selection || null;
    rev.rewritten = d.rewritten || [];
    rev.tab = rev.files.length ? rev.files[0].path : null;
    rev.files.forEach(f => act('review_file', { path: f.path, rid: 'rev-file' }));
    fillReviewPane();
  }
  function closeReview(msg) {
    rev = null;
    view.scratchAgent = null; saveView();
    if (msg) toast(msg);
    renderRoute();
  }
  function renderReview() {
    $('#main').innerHTML =
      '<div class="scratch-wrap sp-open rev-mode">' +
      '<div class="scratch-chat">' +
      '<div class="sc-head"><span class="ttl">Conversation</span><span class="sys js-loadmini"></span></div>' +
      '<div class="conv" id="dash-conv"></div>' +
      '<div class="type-row rev-type"><div class="type-box"><span class="pfx">⟩</span>' +
      '<input id="rev-say" placeholder="Ask about the change — select lines to anchor"></div>' +
      '<button class="btn btn-primary" data-cmd="say-send">Send</button></div>' +
      '<div class="chatbar"><span class="face js-face">◉‿◉</span>' + meterHTML(14) +
      '<button class="pbtn js-micbtn" data-cmd="mic" style="display:inline-flex;color:var(--t2)">' + IC.mic + '</button></div>' +
      '</div>' +
      '<div class="rev-pane" id="rev-pane"></div>' +
      '<div class="rev-phone" id="rev-phone"></div>' +
      '</div>';
    bindR('conversation', () => fillConv('#dash-conv'));
    bindR('session', () => {
      const s = slice('session'); noteSession(s); syncMuteBtns(s);
      const lm = $('.js-loadmini');
      if (lm) lm.textContent = 'cpu ' + (s.cpu_pct || 0).toFixed(1) + ' · mem ' + (s.mem_pct || 0).toFixed(1);
      fillNavGlobals();
    });
    $('#rev-say').addEventListener('keydown', e => { if (e.key === 'Enter') sendSay(); });
    fillReviewPane(); fillConv('#dash-conv'); render('session');
  }
  function fillReviewPane() {
    const pane = $('#rev-pane'), phone = $('#rev-phone');
    if (!pane || !rev) return;
    if (rev.loading) {
      pane.innerHTML = '<div class="rv-loading">◕‿◕ opening review…</div>';
      if (phone) phone.innerHTML = '<div class="rv-loading">◕‿◕ opening review…</div>';
      return;
    }
    const cur = rev.files.find(f => f.path === rev.tab) || rev.files[0] || null;
    const file = cur ? rev.texts[cur.path] : null;
    const leased = ((slice('review').lease_paths) || []).length > 0;
    pane.innerHTML =
      '<div class="rev-head">' +
      '<span class="rev-tag">review</span>' +
      '<span class="rev-file">' + esc(cur ? cur.path : '') + '</span>' +
      '<span class="rev-meta">' + (cur && cur.kind === 'document' ? 'document'
        : 'diff vs ' + esc(rev.base_version || '')) + ' · by <b>' + esc(rev.agent) + '</b></span>' +
      (leased ? '<span class="rev-lease">◆ lease: review</span>' : '') +
      '<div class="rev-acts">' +
      '<button class="btn btn-approve" data-cmd="rev-accept">✓ Accept</button>' +
      '<button class="btn btn-abandon" data-cmd="rev-abandon">' + (rev.abandonArm ? '✕ really abandon?' : '✕ Abandon') + '</button>' +
      '</div></div>' +
      (rev.accepting
        ? '<div class="rev-accept-row"><span class="q">what should the agent learn?</span>' +
          '<input class="rev-sum" name="review-summary" placeholder="optional one-line summary — enter to accept">' +
          '<button class="btn btn-approve" data-cmd="rev-accept-send">✓ Accept</button>' +
          '<button class="btn btn-ghost" data-cmd="rev-accept-cancel">cancel</button></div>'
        : '') +
      '<div class="rev-tabs">' + rev.files.map(f =>
        '<button class="rev-tab' + (f.path === rev.tab ? ' on' : '') + '" data-cmd="rev-tab" data-path="' + esc(f.path) + '">' +
        esc(f.path) + '<span class="kind">' + esc(f.kind) + '</span></button>').join('') + '</div>' +
      '<div class="rev-art" id="rev-art">' +
      (!file
        ? '<div class="rv-loading">loading ' + esc(cur ? cur.path : '') + '…</div>'
        : (file.kind === 'diff' ? diffHTML(file.text, cur.path) : docHTML(file.text, cur.path)) + revMarksHTML(cur.path)) +
      '<div class="rv-chip" id="rev-chip" data-cmd="rev-ask" hidden><span class="fc">◉‿◉</span><span class="tt"></span></div>' +
      '</div>';
    const art = $('#rev-art');
    art.addEventListener('mouseup', onArtMouseUp);
    art.addEventListener('mousedown', e => { if (e.target.closest('.rv-chip')) e.preventDefault(); });
    if (phone) phone.innerHTML = revPhoneHTML();
    $$('.rev-sum').forEach(i =>
      i.addEventListener('keydown', e => { if (e.key === 'Enter') revAcceptSend(); }));
    tick();
  }
  function parseDiff(text) {
    const rows = []; let o = 0, n = 0;
    for (const raw of text.split('\n')) {
      if (raw.startsWith('@@')) {
        const m = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
        if (m) { o = +m[1]; n = +m[2]; }
        rows.push({ t: 'hunk', text: raw });
      } else if (raw.startsWith('+++') || raw.startsWith('---') || raw.startsWith('diff ') || raw.startsWith('index ')) {
        continue;  // file headers say nothing the review header doesn't
      } else if (raw.startsWith('+')) rows.push({ t: 'add', n: n++, text: raw.slice(1) });
      else if (raw.startsWith('-')) rows.push({ t: 'del', o: o++, text: raw.slice(1) });
      else rows.push({ t: 'ctx', o: o++, n: n++, text: raw.slice(1) });
    }
    return rows;
  }
  function diffHTML(text, path) {
    const selOn = rev.selection && rev.selection.path === path;
    const spans = (rev.rewritten || []).filter(r => r.path === path);
    return parseDiff(text).map(r => {
      if (r.t === 'hunk') return '<div class="rv-line hunk"><span class="ln"></span><span class="tx">' + esc(r.text) + '</span></div>';
      const inSel = selOn && r.n != null && r.n >= rev.selection.start_line && r.n <= rev.selection.end_line;
      const inRw = r.n != null && spans.some(s => r.n >= s.start_line && r.n <= s.end_line);
      const cls = 'rv-line' +
        (r.t === 'add' ? (inRw ? ' rw' : ' add') : r.t === 'del' ? ' del' : '') +
        (inSel ? ' sel' : '');
      const sign = r.t === 'add' ? '+' : r.t === 'del' ? '−' : ' ';
      return '<div class="' + cls + '"' + (r.n != null ? ' data-n="' + r.n + '"' : '') + '>' +
        '<span class="ln">' + (r.t === 'del' ? r.o : r.n) + '</span>' +
        '<span class="tx">' + sign + esc(r.text) + '</span></div>';
    }).join('');
  }
  function docHTML(text, path) {
    const selOn = rev.selection && rev.selection.path === path;
    const spans = (rev.rewritten || []).filter(r => r.path === path);
    return text.split('\n').map((l, i) => {
      const n = i + 1;
      const inSel = selOn && n >= rev.selection.start_line && n <= rev.selection.end_line;
      const inRw = spans.some(s => n >= s.start_line && n <= s.end_line);
      return '<div class="rv-line' + (inRw ? ' rw' : '') + (inSel ? ' sel' : '') + '" data-n="' + n + '">' +
        '<span class="ln">' + n + '</span><span class="tx"> ' + esc(l) + '</span></div>';
    }).join('');
  }
  function revMarksHTML(path) {
    return (rev.rewritten || []).filter(r => r.path === path).map(r =>
      '<div class="rv-mark"><span class="dot"></span><span class="tt">lines ' + r.start_line + '–' + r.end_line +
      ' rewritten <span class="js-ago" data-at="' + (+r.at || 0) + '">…</span> ago</span></div>').join('');
  }
  function diffCounts(text) {
    let add = 0, del = 0;
    for (const l of text.split('\n')) {
      if (l.startsWith('+') && !l.startsWith('+++')) add++;
      else if (l.startsWith('-') && !l.startsWith('---')) del++;
    }
    return { add: add, del: del };
  }
  function revPhoneHTML() {
    const ag = (slice('agents').agents || {})[rev.agent] || {};
    let sum = ag.summary || 'the changes are staged for review.';
    if (sum.length > 130) sum = sum.slice(0, 127) + '…';
    const rows = rev.files.map(f => {
      const tx = rev.texts[f.path];
      let tag = '… ' + esc(f.kind);
      if (f.kind === 'document') tag = '<span class="green">new</span> document';
      else if (tx) {
        const cn = diffCounts(tx.text);
        tag = '<span class="green">+' + cn.add + '</span> <span class="red">−' + cn.del + '</span> diff';
      }
      return '<div>' + esc(f.path) + ' ' + tag + '</div>';
    }).join('');
    return '<div class="rp-head"><span class="rev-tag">review</span>' +
      '<span class="rp-id">' + esc(rev.id || '') + ' · ' + esc(rev.agent) + '</span></div>' +
      '<div class="rp-blurb">' + rev.files.length + ' files vs <span class="rp-base">' + esc(rev.base_version || '') + '</span> — ' +
      esc(sum) + ' Full review is a desk task; here you can hear the walkthrough and decide.</div>' +
      '<div class="rp-files">' + rows + '</div>' +
      (rev.accepting
        ? '<div class="rp-acceptbox"><span class="q">what should the agent learn?</span>' +
          '<input class="rev-sum" name="review-summary-phone" placeholder="optional one-line summary">' +
          '<div class="rp-btns"><button class="rp-accept" data-cmd="rev-accept-send">✓ Accept</button>' +
          '<button class="rp-defer" data-cmd="rev-accept-cancel">cancel</button></div></div>'
        : '<div class="rp-btns"><button class="rp-accept" data-cmd="rev-accept">✓ Accept</button>' +
          '<button class="rp-defer" data-cmd="rev-defer">Defer to desk</button></div>');
  }
  function onArtMouseUp(e) {
    if (e.target.closest('.rv-chip')) return;
    setTimeout(() => {
      const art = $('#rev-art'), chip = $('#rev-chip');
      if (!art || !chip || !rev) return;
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed || !sel.rangeCount) { chip.hidden = true; return; }
      const rg = sel.getRangeAt(0);
      let els;
      try { els = $$('.rv-line[data-n]', art).filter(el => rg.intersectsNode(el)); }
      catch (err) { els = []; }
      if (!els.length) { chip.hidden = true; return; }
      const ns = els.map(el => +el.dataset.n);
      const a = Math.min(...ns), b = Math.max(...ns);
      chip.dataset.start = a; chip.dataset.end = b;
      $('.tt', chip).textContent = 'ask Ginu about lines ' + a + '–' + b;
      chip.style.top = Math.max(2, els[0].offsetTop - 36) + 'px';
      chip.hidden = false;
    }, 0);
  }
  function revAcceptSend() {
    const v = $$('.rev-sum').map(x => x.value.trim()).find(x => x) || '';
    act('review_accept', { summary: v });
    closeReview('✓ review accepted');
  }
  bindG('review', d => {
    const a = (d || {}).active;
    // A voice-initiated `review open` never sends the act this client's own
    // openReview() does, so there is no ack and rev would stay null forever
    // — adopt straight from the patch, the same data the ack would have
    // carried. rev is already non-null here for a browser-initiated open
    // (openReview sets it synchronously before the ack arrives), so this
    // only fires for the other side.
    if (!rev && a && a.id) {
      rev = {
        agent: a.agent, loading: false, id: a.id, base_version: a.base_version,
        files: a.files || [], texts: {}, selection: a.selection || null,
        rewritten: a.rewritten || [],
        tab: (a.files || []).length ? a.files[0].path : null,
      };
      view.scratchAgent = a.agent; saveView();
      rev.files.forEach(f => act('review_file', { path: f.path, rid: 'rev-file' }));
      go('dashboard'); renderRoute();
      return;
    }
    // Mirror: closed on another surface (voice abandon/accept, idle expiry)
    // while this client was showing it. Falls back to a `show`-opened panel
    // if the scratchpad still has one, rather than dropping to blank —
    // review and the agent panel share the one browser slot, review wins
    // while both are open server-side.
    if (rev && !rev.loading && (!a || !a.id)) {
      rev = null;
      view.scratchAgent = scratchServerAgent; saveView();
      renderRoute();
      return;
    }
    if (!rev || rev.loading) return;
    if (!a || a.id !== rev.id) return;
    rev.selection = a.selection || null;
    const rw = a.rewritten || [];
    if (rw.length > rev.rewritten.length) {
      const seen = {};
      rw.slice(rev.rewritten.length).forEach(x => {
        if (!seen[x.path]) { seen[x.path] = 1; act('review_file', { path: x.path, rid: 'rev-file' }); }
      });
    }
    rev.rewritten = rw;
    fillReviewPane();
  });

  // ---------- vori-initiated scratchpad (state/29) --------------------------
  // `taskctl show <label>` publishes into agents.scratchpad the same way
  // `review open` publishes into review.active; adopt it here so the panel
  // reaches the browser without a click, reusing renderScratchpad exactly
  // as the click path does. Edge-triggered off the server value (not
  // view.scratchAgent) so a local close doesn't get instantly reopened by
  // an unrelated 'agents' patch, and a locally-opened different agent
  // doesn't get clobbered when the server-opened one closes.
  let scratchServerAgent = null;
  bindG('agents', d => {
    const spAgent = ((d || {}).scratchpad || {}).agent || null;
    if (spAgent === scratchServerAgent) return;
    const prev = scratchServerAgent;
    scratchServerAgent = spAgent;
    if (spAgent) {
      view.scratchAgent = spAgent; saveView();
      if (!rev) { go('dashboard'); renderRoute(); }
    } else if (view.scratchAgent === prev) {
      view.scratchAgent = null; saveView(); renderRoute();
    }
  });

  // ---------- agents -------------------------------------------------------
  const TERMINAL = ['finished', 'failed', 'crashed', 'cancelled'];
  const isLive = a => !TERMINAL.includes(a.status);
  function agentList() { return Object.values(slice('agents').agents || {}); }
  function renderAgents() {
    $('#main').innerHTML =
      '<div class="screen"><div class="ag-head" id="ag-head"></div><div id="ag-body"></div></div>';
    bindR('agents', fillAgents);
    fillAgents();
  }
  // Header counts, control active-states, and body all come from the same
  // filtered live/archived split, and all three are rebuilt together on
  // every 'agents' update — so the tab counts can never drift stale behind
  // a websocket patch, and never disagree with what the body shows.
  function fillAgents() {
    const all = agentList();
    const live = all.filter(isLive);
    const arch = all.filter(a => !isLive(a));
    const head = $('#ag-head');
    if (head) head.innerHTML =
      '<span class="ttl">Agents</span>' +
      '<div class="seg"><button data-cmd="agents-tab" data-tab="live" class="' + (view.agentsTab === 'live' ? 'on' : '') + '">Live · ' + live.length + '</button>' +
      '<button data-cmd="agents-tab" data-tab="archived" class="' + (view.agentsTab === 'archived' ? 'on' : '') + '">Archived · ' + arch.length + '</button></div>' +
      '<div class="ag-tools">' +
      '<div class="seg"><button data-cmd="agents-mode" data-mode="list" class="' + (view.viewMode === 'list' ? 'on' : '') + '">≡ list</button>' +
      '<button data-cmd="agents-mode" data-mode="grid" class="' + (view.viewMode === 'grid' ? 'on' : '') + '">⊞ grid</button></div>' +
      '<div class="seg">' + [2, 4, 6].map(d =>
        '<button data-cmd="density" data-d="' + d + '" class="' + (view.density === d ? 'on' : '') + '">' + d + '</button>').join('') + '</div>' +
      '</div>';
    const el = $('#ag-body'); if (!el) return;
    if (view.agentsTab === 'archived') {
      el.innerHTML = arch.length ? arch.map(a =>
        '<div class="arch-row"><div class="r1"><span class="lbl">' + esc(a.label) + '</span>' +
        '<span class="st ' + stColor(a.status) + '">' + a.status + '</span>' +
        '<span class="when">' + fmtSpan(a.spawned_at, a.updated_at) + '</span></div>' +
        '<div class="sum">' + esc(a.summary || 'No summary recorded.') + '</div>' +
        '<button class="logs" data-cmd="agent-detail" data-agent="' + esc(a.label) + '">view logs ⟩</button></div>'
      ).join('') : '<div class="soon-wrap"><span class="face">◉‿◉</span><span class="desc">Nothing archived yet.</span></div>';
      return;
    }
    if (!live.length) {
      el.innerHTML = '<div class="soon-wrap"><span class="face">◉‿◉</span><span class="desc">No agents yet — ask Ginu to spawn one.</span></div>';
      return;
    }
    const order = { blocked: 0, running: 1, finished: 2, failed: 3, crashed: 3, cancelled: 4 };
    const liveSorted = live.slice().sort((a, b) => (order[a.status] ?? 5) - (order[b.status] ?? 5));
    if (view.viewMode === 'list') {
      el.innerHTML = '<div class="ag-list">' + liveSorted.map(a => {
        const cls = a.status === 'blocked' ? 'blocked' : TERMINAL.includes(a.status) && a.status !== 'finished' ? 'failed' : a.status;
        const sub = a.status === 'blocked' ? 'BLOCKED ' + fmtRun(a.blocked_since)
          : a.status === 'running' ? 'running · ' + fmtRun(a.spawned_at) : a.status;
        return '<div class="ag-lrow ' + cls + '" data-cmd="agent-detail" data-agent="' + esc(a.label) + '">' +
          '<span class="dot ' + a.status + '"></span><span class="lbl">' + esc(a.label) + '</span>' +
          '<span class="sub">' + esc(sub) + '</span>' +
          (a.status === 'blocked' ? '<span class="question">“' + esc(a.question) + '”</span>' : '') + '</div>';
      }).join('') + '</div>';
      return;
    }
    el.innerHTML = '<div class="ag-grid d' + view.density + '">' + liveSorted.map(a => tileHTML(a, view.density)).join('') + '</div>';
  }
  function stColor(st) {
    return st === 'finished' ? 'green' : st === 'blocked' ? 'amber'
      : (st === 'failed' || st === 'crashed') ? 'red' : st === 'running' ? 'azure' : 't3';
  }
  function tileHTML(a, d) {
    const open = ' data-cmd="agent-detail" data-agent="' + esc(a.label) + '"';
    const lastTail = (a.tail || [])[a.tail ? a.tail.length - 1 : 0] || '';
    if (a.status === 'blocked') {
      return '<div class="tile blocked"' + open + '>' +
        '<div class="trow"><span class="dot blocked"></span><span class="lbl">' + esc(a.label) + '</span>' +
        '<span class="sub">BLOCKED ' + fmtRun(a.blocked_since) + '</span></div>' +
        (d <= 4 ? '<div class="question">“' + esc(a.question) + '”</div>' +
          '<div class="btns"><button class="btn btn-answer" data-cmd="answer" data-agent="' + esc(a.label) + '">Answer</button>' +
          '<button class="btn btn-cancel" data-cmd="cancel-task" data-agent="' + esc(a.label) + '">Cancel task</button></div>'
          : '<div class="mini-tail"><div>' + esc(a.question) + '</div></div>') +
        '<div class="foot"><span>' + esc(a.model) + ' · ' + a.tool_uses + ' tools</span><span>' + esc(a.role) + '</span></div></div>';
    }
    const dotCls = a.status;
    if (d === 6) {
      return '<div class="tile ' + a.status + '"' + open + '>' +
        '<div class="trow"><span class="dot ' + dotCls + '"></span><span class="lbl">' + esc(a.label) + '</span></div>' +
        '<div class="mini-tail"><div>' + esc(lastTail) + '</div></div></div>';
    }
    const foot = '<div class="foot"><span>' + esc(a.model) + ' · ' + a.tool_uses + ' tools</span>' +
      '<span>' + (a.status === 'running' ? 'running ' + fmtRun(a.spawned_at) : esc(a.role)) + '</span></div>';
    if (d === 4) {
      let mid, extra = '';
      if (a.status === 'finished') {
        mid = '<div class="task">' + esc(a.summary || a.task) + '</div>';
        extra = '<div class="btns"><button class="btn btn-green" data-cmd="review-changes" data-agent="' + esc(a.label) + '">Review changes</button>' +
          '<button class="btn btn-dim" data-cmd="archive" data-agent="' + esc(a.label) + '">Archive</button></div>';
      } else if (a.status === 'failed' || a.status === 'crashed') {
        mid = '<div class="task">' + esc(a.summary || a.task) + '</div>';
        extra = '<div class="btns"><button class="btn btn-ghost" data-cmd="agent-detail" data-agent="' + esc(a.label) + '">View logs</button>' +
          '<button class="btn btn-dim" data-cmd="respawn">Respawn</button></div>';
      } else {
        mid = '<div class="task">' + esc(a.task) + '</div>' +
          '<div class="mini-tail">' + (a.tail || []).slice(-2).map(l => '<div>' + esc(l) + '</div>').join('') + '</div>';
      }
      return '<div class="tile ' + a.status + '"' + open + '>' +
        '<div class="trow"><span class="dot ' + dotCls + '"></span><span class="lbl">' + esc(a.label) + '</span>' +
        '<span class="sub">' + (a.status === 'running' ? esc(a.role) : a.status) + '</span></div>' + mid + extra + foot + '</div>';
    }
    // d === 2 — full task, pid, base branch, three tail lines
    return '<div class="tile ' + a.status + '"' + open + '>' +
      '<div class="trow"><span class="dot ' + dotCls + '"></span><span class="lbl" style="flex-shrink:0">' + esc(a.label) + '</span>' +
      '<span class="sub" style="margin-left:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex-shrink:1">' + esc(a.role) + ' · ' + esc(a.model) + ' · pid ' + a.pid + ' · base ' + esc(a.base_branch) + '</span>' +
      '<span class="sub">' + a.tool_uses + ' tools · ' + (a.status === 'running' ? fmtRun(a.spawned_at) : a.status) + '</span></div>' +
      '<div class="task" style="max-height:none">' + esc(a.task) + '</div>' +
      '<div class="mini-tail">' + (a.tail || []).slice(-3).map(l => '<div>' + esc(l) + '</div>').join('') + '</div></div>';
  }

  function renderAgentDetail(label) {
    const ag = (slice('agents').agents || {})[label];
    if (!ag && Object.keys(slice('agents').agents || {}).length) { go('agents'); return; }
    $('#main').innerHTML =
      '<div class="dash">' +
      '<div class="det-head"><button class="back" data-cmd="nav" data-route="agents">‹ agents</button>' +
      '<span class="dot js-ddot" style="width:8px;height:8px;border-radius:50%"></span>' +
      '<span class="lbl">' + esc(label) + '</span><span class="sub js-dsub"></span><span class="ids js-dids"></span></div>' +
      '<div class="det-body"><div class="det-main">' +
      '<div class="det-tail" id="det-tail"></div>' +
      '<div class="det-prompt"><span class="pfx">⟩</span>' +
      '<input id="det-input" placeholder="Talk to this agent directly…">' +
      '<button class="btn btn-primary" data-cmd="agent-send" data-agent="' + esc(label) + '">Send</button></div></div>' +
      '<div class="det-side" id="det-side"></div></div></div>';
    const fill = () => {
      const a = (slice('agents').agents || {})[label];
      if (!a) return;
      const dot = $('.js-ddot'); if (dot) dot.className = 'dot ' + a.status + ' js-ddot';
      const sub = $('.js-dsub'); if (sub) sub.textContent = a.role + ' · ' + a.model + ' · ' + a.status + ' · ' + a.tool_uses + ' tools';
      const ids = $('.js-dids');
      if (ids) ids.textContent = shortId(a.session_id) + ' · pid ' + a.pid;
      const tail = $('#det-tail');
      if (tail) {
        const stick = tail.scrollTop + tail.clientHeight >= tail.scrollHeight - 8;
        tail.innerHTML = (a.tail || []).map(tailLineHTML).join('') +
          (a.status === 'finished' ? '<div class="tl-done">✓ finished — summary written</div>' : '');
        if (stick || !tail.dataset.seen) { tail.scrollTop = tail.scrollHeight; tail.dataset.seen = '1'; }
      }
      const side = $('#det-side');
      if (side) side.innerHTML =
        '<div><span class="k">task</span><span class="task-v">' + esc(a.task) + '</span></div>' +
        '<div><span class="k">worktree</span>' + esc(a.worktree_path) + '</div>' +
        '<div><span class="k">base branch</span>' + esc(a.base_branch) + ' @ ' + esc(a.base_commit) + '</div>' +
        '<div><span class="k">spawned / updated</span>' + fmtTime(a.spawned_at) + ' → ' + fmtTime(a.updated_at) + '</div>' +
        (a.question ? '<div><span class="k">blocked on</span><span class="task-v amber">' + esc(a.question) + '</span></div>' : '') +
        (a.status === 'finished'
          ? '<button class="btn btn-green" data-cmd="review-changes" data-agent="' + esc(a.label) + '" style="align-self:flex-start;margin-top:2px">Review changes</button>'
          : '');
    };
    bindR('agents', fill);
    $('#det-input').addEventListener('keydown', e => { if (e.key === 'Enter') sendAgentPrompt(label); });
    fill();
  }
  const shortId = id => (id || '').length > 12 ? id.slice(0, 8) + '…' + id.slice(-4) : (id || '');
  function sendAgentPrompt(label) {
    const inp = $('#det-input');
    if (!inp || !inp.value.trim()) return;
    act('agent_send', { label: label, text: inp.value.trim() });
    inp.value = '';
  }

  // ---------- memory -------------------------------------------------------
  let memSel = null, memEditing = null;
  function memEntries(name) {
    if (!FIX) {
      if (!memServerEntries[name]) {
        memServerEntries[name] = [];
        act('memory_read', { name: name, rid: name });
      }
      return memServerEntries[name];
    }
    const f = (slice('memory_meta').files || []).find(x => x.name === name);
    if (f && Array.isArray(f.entries)) return f.entries;
    const ex = (window.VORI_FIXTURE_EXTRA || {}).memoryEntries || {};
    return ex[name] || [];
  }
  function renderMemory() {
    $('#main').innerHTML =
      '<div class="mem-wrap">' +
      '<div class="mem-side"><div class="top"><span class="ttl">Memory</span>' +
      '<div class="searchbox">⌕<input id="mem-search" placeholder="search all memory"></div></div>' +
      '<div id="mem-files"></div><div id="mem-incog"></div></div>' +
      '<div class="mem-main"><div class="mem-rhead" id="mem-rhead"></div>' +
      '<div class="mem-entries" id="mem-entries"></div></div></div>';
    bindR('memory_meta', fillMemory);
    bindR('session', fillMemIncog);
    $('#mem-search').addEventListener('input', fillMemEntries);
    fillMemory(); fillMemIncog();
  }
  function fillMemory() {
    const files = slice('memory_meta').files || [];
    if (!memSel || !files.some(f => f.name === memSel)) memSel = files.length ? files[0].name : null;
    const el = $('#mem-files'); if (!el) return;
    el.innerHTML = files.map(f =>
      '<button class="mem-file' + (f.name === memSel ? ' on' : '') + '" data-cmd="mem-file" data-name="' + esc(f.name) + '">' +
      '<span class="r"><span class="nm">' + esc(f.name) + '</span><span class="ln">' + f.lines + ' lines</span></span>' +
      '<span class="kind">' + esc(f.kind) + ' · updated ' + fmtTime(f.updated_at) + '</span></button>'
    ).join('');
    fillMemEntries();
  }
  function fillMemIncog() {
    const el = $('#mem-incog'); if (!el) return;
    const inc = slice('memory_meta').incognito || slice('session').incognito;
    el.innerHTML = inc ? '<div class="incog"><span>◐ incognito</span><span class="sub">this session writes nothing</span></div>' : '';
    fillNavGlobals();
  }
  function fillMemEntries() {
    const head = $('#mem-rhead'), body = $('#mem-entries');
    if (!head || !body) return;
    const files = slice('memory_meta').files || [];
    const q = ($('#mem-search') || { value: '' }).value.trim().toLowerCase();
    const sel = files.find(f => f.name === memSel);
    if (q) {
      head.innerHTML = '<span class="nm">search</span><span class="prov">“' + esc(q) + '” across all memory</span>';
      let out = '';
      for (const f of files) {
        memEntries(f.name).forEach((e, i) => {
          if ((e.text || '').toLowerCase().includes(q)) out += entryHTML(f.name, e, i, true);
        });
      }
      body.innerHTML = out || '<div class="t4" style="padding:10px 12px;font:400 12px var(--sans)">nothing matches</div>';
      return;
    }
    if (!sel) { head.innerHTML = ''; body.innerHTML = ''; return; }
    head.innerHTML = '<span class="nm">' + esc(sel.name) + '</span><span class="prov">' + esc(sel.provenance) + '</span>';
    const es = memEntries(sel.name);
    body.innerHTML = es.map((e, i) => entryHTML(sel.name, e, i, false)).join('') +
      '<div class="mem-provline">provenance: ' + esc(sel.provenance) + ' · edit = delete + add</div>';
  }
  function entryHTML(name, e, i, badge) {
    if (memEditing && memEditing.name === name && memEditing.i === i) {
      return '<div class="mem-entry" style="background:var(--bg2)"><span class="tm">' + esc(e.time) + '</span>' +
        '<input id="mem-edit-input" value="' + esc(e.text) + '" data-name="' + esc(name) + '" data-i="' + i + '">' +
        '<span class="ops"><button data-cmd="mem-edit-save" data-name="' + esc(name) + '" data-i="' + i + '">save ⏎</button></span></div>';
    }
    return '<div class="mem-entry">' +
      (badge ? '<span class="mem-badge">' + esc(name) + '</span>' : '') +
      '<span class="tm">' + esc(e.time) + '</span><span class="tx">' + esc(e.text) + '</span>' +
      '<span class="ops"><button data-cmd="mem-edit" data-name="' + esc(name) + '" data-i="' + i + '">edit ✎</button> · ' +
      '<button data-cmd="mem-del" data-name="' + esc(name) + '" data-i="' + i + '">delete ✕</button></span></div>';
  }

  // ---------- settings -----------------------------------------------------
  const VOICES = ['af_heart', 'af_bella', 'af_nicole', 'af_sarah', 'af_sky',
                  'am_adam', 'am_michael', 'bf_emma', 'bf_isabella', 'bm_george', 'bm_lewis'];
  let profEditing = null;
  function renderSettings() {
    $('#main').innerHTML =
      '<div class="screen"><div class="set-grid">' +
      '<div class="set-card" id="set-voice"></div>' +
      '<div style="display:flex;flex-direction:column;gap:24px">' +
      '<div class="set-card" id="set-tune"></div>' +
      '<div class="set-card" id="set-theme"></div>' +
      '<div class="set-card" id="set-keys"></div></div>' +
      '<div class="set-card set-span" id="set-profile"></div>' +
      '</div></div>';
    bindR('settings', fillSettings);
    bindR('profile', fillProfile);
    fillSettings(); fillProfile();
  }
  function fillSettings() {
    const st = slice('settings');
    const sv = $('#set-voice');
    if (sv) sv.innerHTML =
      '<div class="hd"><span class="nm">Voice</span><span class="sub">Kokoro-82M, local</span></div>' +
      '<div class="set-quote">“The worker finished the token path — two files changed, tests green.”</div>' +
      '<div class="voice-grid">' + VOICES.map(v =>
        '<div class="voice-cell' + (st.voice === v ? ' on' : '') + '" data-cmd="set-voice" data-voice="' + v + '">' +
        '<button class="play" data-cmd="play-sample" data-voice="' + v + '">▶</button>' + v +
        (v === 'af_heart' ? '<span class="def">default</span>' : '') + '</div>').join('') + '</div>';
    const tune = $('#set-tune');
    if (tune) {
      const sp = st.speed || { current: 1.2, min: 0.7, max: 1.6, step: 0.1 };
      const ad = st.adaptive || { eagerness: 0.8, pause_floor_ms: 0 };
      const nseg = Math.round((sp.max - sp.min) / sp.step) + 1;
      const filled = Math.round((sp.current - sp.min) / sp.step) + 1;
      let segs = '';
      for (let i = 0; i < nseg; i++) {
        let cls = '';
        if (i < filled) cls = i >= filled - 1 ? 'f4' : i >= filled - 2 ? 'f3' : i >= filled - 4 ? 'f2' : 'f1';
        segs += '<i class="' + cls + '"></i>';
      }
      tune.innerHTML =
        '<div style="display:flex;flex-direction:column;gap:10px">' +
        '<div class="eag-row"><span class="nm">Eagerness</span><span class="val js-eagval">' + (+ad.eagerness).toFixed(1) + '</span></div>' +
        '<input type="range" class="eag" id="eag-slider" min="0" max="1" step="0.05" value="' + ad.eagerness + '" style="--fill:' + (ad.eagerness * 100) + '%">' +
        '<span class="set-note">This adjusts itself as you talk to Ginu. · pause floor ' + Math.round(ad.pause_floor_ms) + ' ms, learned</span></div>' +
        '<div style="display:flex;flex-direction:column;gap:10px">' +
        '<div class="eag-row"><span class="nm">Speed</span><span class="val azure">' + sp.current.toFixed(1) + '×</span></div>' +
        '<div class="speed-row"><button class="stepbtn" data-cmd="speed" data-delta="-1">−</button>' +
        '<div class="speed-segs">' + segs + '</div>' +
        '<button class="stepbtn" data-cmd="speed" data-delta="1">+</button></div>' +
        '<span class="set-note">' + sp.min + '–' + sp.max + ', step ' + sp.step + ' · also voice-instructable: “Ginu, talk faster” — persists</span></div>' +
        '<div style="display:flex;flex-direction:column;gap:10px"><span class="nm" style="font:600 13px/1 var(--sans);color:var(--t1)">Tone</span>' +
        '<div class="seg">' + ['warm', 'professional', 'boss'].map(t =>
          '<button data-cmd="tone" data-tone="' + t + '" class="' + (st.tone === t ? 'on' : '') + '">' + t + '</button>').join('') + '</div></div>';
      const sl = $('#eag-slider');
      sl.addEventListener('input', () => {
        $('.js-eagval').textContent = (+sl.value).toFixed(2).replace(/0$/, '');
        sl.style.setProperty('--fill', (sl.value * 100) + '%');
      });
      sl.addEventListener('change', () => act('set_eagerness', { value: +sl.value }));
    }
    const th = $('#set-theme');
    if (th) th.innerHTML =
      '<div class="hd"><span class="nm">Theme</span><span class="sub">dark-first product</span></div>' +
      '<div class="seg">' + ['dark', 'light', 'system'].map(t =>
        '<button data-cmd="theme" data-theme="' + t + '" class="' + (view.theme === t ? 'on' : '') + '">' + t + '</button>').join('') + '</div>' +
      '<span class="set-note">Same four state hues, contrast-corrected for paper-warm surfaces. Stored in this browser.</span>';
    const keys = $('#set-keys');
    if (keys) keys.innerHTML =
      '<div class="hd"><span class="nm">Keyboard</span><span class="sub">terminal bindings · display-only</span></div>' +
      '<div class="key-grid">' + (st.keyboard || []).map(k =>
        '<div class="key-row' + (k.advertised ? '' : ' dim') + '"><span>' + esc(k.action) + '</span><span class="kk">' + esc(k.keys) + '</span></div>').join('') + '</div>';
  }
  function fillProfile() {
    const el = $('#set-profile'); if (!el) return;
    const fields = slice('profile').fields || [];
    el.innerHTML =
      '<div class="hd"><span class="nm">Profile</span><span class="sub" style="font-family:var(--sans);font-size:11px">Ginu seeded this by asking at first run · every field editable</span></div>' +
      '<div class="prof-grid">' + fields.map(f => {
        const vcls = f.key === 'name' ? 'amber' : f.key === 'wake_word' ? 'azure' : '';
        if (profEditing === f.key) {
          return '<div class="prof-card"><span class="k">' + esc(f.key) + ' · editing</span>' +
            '<input id="prof-edit-input" value="' + esc(f.value) + '" data-key="' + esc(f.key) + '">' +
            '<span class="ops"><button data-cmd="prof-save" data-key="' + esc(f.key) + '">save ⏎</button></span></div>';
        }
        return '<div class="prof-card"><span class="k">' + esc(f.key) + ' · ' + esc(f.learned) + '</span>' +
          '<span class="v ' + vcls + '">' + esc(f.value) + '</span>' +
          '<span class="ops"><button data-cmd="profile-edit" data-key="' + esc(f.key) + '">✎ edit</button> · ' +
          '<button data-cmd="profile-del" data-key="' + esc(f.key) + '">✕ delete</button></span></div>';
      }).join('') + '</div>';
    const inp = $('#prof-edit-input');
    if (inp) {
      inp.focus();
      inp.addEventListener('keydown', e => { if (e.key === 'Enter') saveProfileEdit(inp.dataset.key); });
    }
  }
  function saveProfileEdit(key) {
    const inp = $('#prof-edit-input');
    if (inp && inp.value.trim()) act('profile_set', { key: key, value: inp.value.trim() });
    profEditing = null;
    fillProfile();
  }

  // ---------- about ---------------------------------------------------------
  function renderAbout() {
    $('#main').innerHTML =
      '<div class="screen about-page" style="display:flex;flex-direction:column;align-items:center">' +
      '<!-- ============ HERO ============ -->' +
      '<div class="ab-sect" style="width:100%;display:flex;flex-direction:column;align-items:center;padding:110px 32px 90px;box-sizing:border-box;border-bottom:1px solid #1A1D2E;background:radial-gradient(ellipse 60% 50% at 50% 0%,#14172A 0%,#0E0E14 70%)">' +
      '  <div style="animation:fadeUp .8s .05s both;font:700 22px/1.35 \'JetBrains Mono\',monospace;text-align:center">' +
      '    <div><span style="color:#565F89">▛▀▀▀▀▀▜</span></div>' +
      '    <div><span style="color:#565F89">▌ </span><span style="color:#9ECE6A;animation:vblink 4.6s infinite">◉</span><span style="display:inline-grid;color:#9ECE6A;vertical-align:baseline"><span style="grid-area:1/1;opacity:1;animation:mcyc 3.2s steps(1) 0s infinite">‿</span><span style="grid-area:1/1;opacity:0;animation:mcyc 3.2s steps(1) .8s infinite">◡</span><span style="grid-area:1/1;opacity:0;animation:mcyc 3.2s steps(1) 1.6s infinite">○</span><span style="grid-area:1/1;opacity:0;animation:mcyc 3.2s steps(1) 2.4s infinite">◯</span></span><span style="color:#9ECE6A;animation:vblink 4.6s infinite">◉</span><span style="color:#565F89"> ▐</span></div>' +
      '    <div><span style="color:#565F89">▙▄▄▄▄▄▟</span></div>' +
      '    <div style="color:#9ECE6A"><span style="display:inline-block;transform-origin:bottom;animation:eq 1.3s 0s ease-in-out infinite">▃</span><span style="display:inline-block;transform-origin:bottom;animation:eq 1.1s .15s ease-in-out infinite">▅</span><span style="display:inline-block;transform-origin:bottom;animation:eq .9s .3s ease-in-out infinite">█</span><span style="display:inline-block;transform-origin:bottom;animation:eq 1.2s .1s ease-in-out infinite">▇</span><span style="display:inline-block;transform-origin:bottom;animation:eq 1s .25s ease-in-out infinite">█</span><span style="display:inline-block;transform-origin:bottom;animation:eq 1.15s .05s ease-in-out infinite">▅</span><span style="display:inline-block;transform-origin:bottom;animation:eq 1.05s .2s ease-in-out infinite">▃</span></div>' +
      '    <div style="color:#7AA2F7;letter-spacing:2px">v o r i</div>' +
      '  </div>' +
      '  <h1 class="ab-hero">Fully conversational.<br><span style="color:#7AA2F7">Entirely on your machine.</span></h1>' +
      '  <p style="animation:fadeUp .8s .35s both;max-width:680px;text-align:center;font:400 18px/1.6 \'IBM Plex Sans\',sans-serif;color:#8A93B8;margin:24px 0 0;font-style:italic;text-wrap:pretty">Not dictation. Not push-to-talk. A colleague in your ear that runs multiple agents, schedules your attention, remembers between sessions, and never sends your voice to a cloud.</p>' +
      '  <div class="ab-stats" style="animation:fadeUp .8s .5s both;display:flex;gap:64px;margin-top:52px;flex-wrap:wrap;justify-content:center">' +
      '    <div style="display:flex;flex-direction:column;align-items:center;gap:8px"><span style="font:700 44px/1 \'JetBrains Mono\',monospace;color:#9ECE6A">0</span><span style="font:400 11px/1.4 \'IBM Plex Sans\',sans-serif;color:#565F89;text-align:center">cloud round trips<br>for speech</span></div>' +
      '    <div style="display:flex;flex-direction:column;align-items:center;gap:8px"><span style="font:700 44px/1 \'JetBrains Mono\',monospace;color:#E4E9FB">18×</span><span style="font:400 11px/1.4 \'IBM Plex Sans\',sans-serif;color:#565F89;text-align:center">real-time<br>transcription</span></div>' +
      '    <div style="display:flex;flex-direction:column;align-items:center;gap:8px"><span style="font:700 44px/1 \'JetBrains Mono\',monospace;color:#E4E9FB">43<span style="font-size:22px">ms</span></span><span style="font:400 11px/1.4 \'IBM Plex Sans\',sans-serif;color:#565F89;text-align:center">interruption<br>stop</span></div>' +
      '    <div style="display:flex;flex-direction:column;align-items:center;gap:8px"><span style="font:700 44px/1 \'JetBrains Mono\',monospace;color:#7AA2F7">$0</span><span style="font:400 11px/1.4 \'IBM Plex Sans\',sans-serif;color:#565F89;text-align:center">voice minutes,<br>forever</span></div>' +
      '  </div>' +
      '  <p style="animation:fadeUp .8s .6s both;max-width:640px;text-align:center;font:400 15px/1.7 \'IBM Plex Sans\',sans-serif;color:#6A7396;margin:44px 0 0;text-wrap:pretty">Earphones in. Talk like you would to a colleague — Ginu runs and supervises agents in their own git worktrees. Your voice never leaves your Mac.</p>' +
      '</div>' +
      '<!-- ============ WHY VOICE ============ -->' +
      '<div class="ab-sect" style="width:100%;max-width:1080px;padding:96px 32px;display:flex;flex-direction:column;gap:40px;box-sizing:border-box">' +
      '  <div style="display:flex;flex-direction:column;gap:16px;max-width:720px">' +
      '    <span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#565F89;letter-spacing:2px">01 · WHY VOICE</span>' +
      '    <h2 style="font:700 36px/1.15 \'Space Grotesk\',sans-serif;letter-spacing:-.5px;color:#E4E9FB;margin:0;text-wrap:balance">Agents got autonomous. You didn\'t get faster at typing.</h2>' +
      '    <p style="font:400 16px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;margin:0;text-wrap:pretty">In an agentic workflow <b style="color:#C0CAF5">you are the scarce resource being scheduled</b> — the agents can work all day, but your attention can\'t. Voice fixes the two costs that keyboards impose on orchestration:</p>' +
      '  </div>' +
      '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:20px">' +
      '    <div class="ab-card" style="padding:28px">' +
      '      <div style="font:600 18px/1 \'Space Grotesk\',sans-serif;color:#9ECE6A;margin-bottom:12px">Direction is cheap.</div>' +
      '      <div style="font:400 15px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Saying <span style="color:#E8B974">"spawn someone to chase that flaky test, and show me the auth diff when it\'s ready"</span> costs three seconds and no context switch. Ginu runs both, and tells you when there\'s something worth hearing.</div>' +
      '    </div>' +
      '    <div class="ab-card" style="padding:28px">' +
      '      <div style="font:600 18px/1 \'Space Grotesk\',sans-serif;color:#7AA2F7;margin-bottom:12px">Attention is protected.</div>' +
      '      <div style="font:400 15px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Ginu has a real attention model — priority bands, a when-to-speak policy, backoff when you ignore it, absence detection when you leave. Routine completions wait for a gap; a worker about to do something irreversible interrupts you. That discipline is the product.</div>' +
      '    </div>' +
      '  </div>' +
      '  <div style="display:flex;flex-direction:column;gap:0;border:1px solid #1F2438;border-radius:12px;overflow:hidden">' +
      '    <div style="display:flex;gap:24px;padding:26px 28px;align-items:baseline"><span style="font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px;flex-shrink:0">built</span><div style="font:400 15px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty"><b style="color:#E4E9FB">Multi work stream, one conversation.</b> Spawn, question, redirect, cancel — several agents in parallel, each reporting back as one spoken sentence.</div></div>' +
      '    <div style="display:flex;gap:24px;padding:26px 28px;align-items:baseline;border-top:1px solid #1F2438"><span style="font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px;flex-shrink:0">built</span><div style="font:400 15px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty"><b style="color:#E4E9FB">It persists.</b> Registry, notes, your speaking rhythm and every open loop survive a restart — and Ginu tells you honestly what didn\'t: <span style="font-style:italic;color:#A9C8F5">"Three agents were running when I went down. None survived."</span></div></div>' +
      '    <div style="display:flex;gap:24px;padding:26px 28px;align-items:baseline;border-top:1px solid #1F2438"><span style="font:500 11px/1 \'JetBrains Mono\',monospace;color:#565F89;border:1px solid #2A2F45;border-radius:3px;padding:3px 6px;flex-shrink:0">benchmark pending</span><div style="font:400 15px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty"><b style="color:#E4E9FB">It\'s token-efficient by architecture.</b> Workers get a delta-fed brief, never the transcript (<span style="font-family:\'JetBrains Mono\',monospace;color:#C0CAF5">$0.0207</span> first turn); a byte-stable prompt prefix keeps the cache hot (<span style="font-family:\'JetBrains Mono\',monospace;color:#C0CAF5">11,158 → 75</span> tokens, turn 1 → 2). Voice vs typed end-to-end is Benchmark B1 — published when run.</div></div>' +
      '  </div>' +
      '</div>' +
      '<!-- ============ HOW IT WORKS ============ -->' +
      '<div style="width:100%;border-top:1px solid #1A1D2E;border-bottom:1px solid #1A1D2E;background:#0B0B10;display:flex;justify-content:center">' +
      '<div class="ab-sect" style="width:100%;max-width:1080px;padding:96px 32px;display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:56px;box-sizing:border-box;align-items:start">' +
      '  <div style="display:flex;flex-direction:column;gap:16px">' +
      '    <span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#565F89;letter-spacing:2px">02 · HOW IT WORKS</span>' +
      '    <h2 style="font:700 36px/1.15 \'Space Grotesk\',sans-serif;letter-spacing:-.5px;color:#E4E9FB;margin:0">No cloud round trip for speech. <span style="color:#9ECE6A">Zero.</span></h2>' +
      '    <p style="font:400 15px/1.75 \'IBM Plex Sans\',sans-serif;color:#8A93B8;margin:8px 0 0;text-wrap:pretty">Every stage streams. Turn-taking is layered and inspectable: calibrated acoustic gates, a local prosody model, and a pause floor <b style="color:#C0CAF5">learned from your own rhythm</b>. Every decision lands in a log you can read.</p>' +
      '  </div>' +
      '  <div style="display:flex;flex-direction:column;align-items:stretch;font:500 12px/1.5 \'JetBrains Mono\',monospace">' +
      '    <div style="background:#12141F;border:1px solid #252A44;border-radius:9px;padding:14px 18px;display:flex;justify-content:space-between;align-items:center"><span style="color:#C0CAF5">mic ⟶ VAD <span style="color:#565F89">(Silero, 32 ms frames)</span></span><span style="color:#9ECE6A">●</span></div>' +
      '    <div style="align-self:center;width:2px;height:34px;background:#1F2438;position:relative;overflow:hidden"><div style="position:absolute;left:-2px;width:6px;height:6px;border-radius:50%;background:#9ECE6A;animation:flowY 1.6s linear infinite"></div></div>' +
      '    <div style="background:#12141F;border:1px solid #252A44;border-radius:9px;padding:14px 18px"><span style="color:#C0CAF5">Whisper large-v3-turbo</span> <span style="color:#565F89">— MLX, on-device, ~18× real-time</span><div style="color:#565F89;margin-top:4px">your words — live, as you say them</div></div>' +
      '    <div style="align-self:center;width:2px;height:34px;background:#1F2438;position:relative;overflow:hidden"><div style="position:absolute;left:-2px;width:6px;height:6px;border-radius:50%;background:#9ECE6A;animation:flowY 1.6s .5s linear infinite"></div></div>' +
      '    <div style="background:#161A2C;border:1px solid #3B4261;border-radius:9px;padding:16px 18px;animation:pulseB 2.6s infinite"><span style="color:#E4E9FB">the orchestrator</span><div style="color:#565F89;margin-top:4px">attention model · state layer — facts in, everything queryable</div></div>' +
      '    <div style="align-self:center;width:2px;height:34px;background:#1F2438;position:relative;overflow:hidden"><div style="position:absolute;left:-2px;width:6px;height:6px;border-radius:50%;background:#7AA2F7;animation:flowY 1.6s .2s linear infinite"></div></div>' +
      '    <div style="background:#12141F;border:1px solid #252A44;border-radius:9px;padding:14px 18px"><span style="color:#C0CAF5">Claude CLI</span> <span style="color:#565F89">— your agent, your context: appended, never replaced</span></div>' +
      '    <div style="align-self:center;width:2px;height:34px;background:#1F2438;position:relative;overflow:hidden"><div style="position:absolute;left:-2px;width:6px;height:6px;border-radius:50%;background:#E8B974;animation:flowY 1.6s .8s linear infinite"></div></div>' +
      '    <div style="background:#12141F;border:1px solid #252A44;border-radius:9px;padding:14px 18px"><span style="color:#E8B974">agents × N</span> <span style="color:#565F89">— own git worktrees, own registry records</span><div style="color:#565F89;margin-top:4px">handovers ⟶ one spoken sentence</div></div>' +
      '    <div style="align-self:center;width:2px;height:34px;background:#1F2438;position:relative;overflow:hidden"><div style="position:absolute;left:-2px;width:6px;height:6px;border-radius:50%;background:#7AA2F7;animation:flowY 1.6s 1.1s linear infinite"></div></div>' +
      '    <div style="background:#12141F;border:1px solid #252A44;border-radius:9px;padding:14px 18px;display:flex;justify-content:space-between;align-items:center"><span><span style="color:#7AA2F7">Kokoro-82M TTS</span> <span style="color:#565F89">— on-device, ~4× real-time ⟶ your ears</span></span></div>' +
      '    <div style="color:#565F89;text-align:center;margin-top:12px">43 ms blocks — interrupt it mid-word</div>' +
      '  </div>' +
      '</div>' +
      '</div>' +
      '<!-- ============ NOVEL ============ -->' +
      '<div class="ab-sect" style="width:100%;max-width:1080px;padding:96px 32px;display:flex;flex-direction:column;gap:40px;box-sizing:border-box">' +
      '  <div style="display:flex;flex-direction:column;gap:16px;max-width:720px">' +
      '    <span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#565F89;letter-spacing:2px">03 · WHAT IS GENUINELY NOVEL</span>' +
      '    <h2 style="font:700 36px/1.15 \'Space Grotesk\',sans-serif;letter-spacing:-.5px;color:#E4E9FB;margin:0">Headline + mechanism. No adjectives without machinery.</h2>' +
      '  </div>' +
      '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:20px">' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">01</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">An attention model, not notifications.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px">built</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Facts get scored 5 narration → 90 grave; a when-to-speak policy reads the room and backs off when ignored. Open loops never expire silently.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">02</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Turn-taking that adapts to you.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px">built</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Your turn-ending silence is learned from your own gaps (350–1500 ms), penalized when wrong — 1,807 logged gate decisions.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">03</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Interruption it survives being wrong about.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px">built</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Duck → transcribe → classify. A false trigger salvages the killed sentence and resumes without repeating what you heard.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">04</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Real agents, honest ledger.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px">built</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Own process, own worktree, atomic registry record. Crashes are reconstructed from transcripts and said out loud.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">05</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Consent you speak.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px">built</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Risky actions block, get classified, and ask in words. Irreversible ones interrupt. Standing grants are a file you own.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">06</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Your phone, your Mac.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#0E0E14;background:#9ECE6A;border-radius:3px;padding:4px 7px">built</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">QR + passcode over WebRTC, bounded 30 min–12 h, walking mode. There is no cloud session.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">07</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Review you can point at.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#E8B974;border:1px solid #4A3A22;background:#1A1610;border-radius:3px;padding:4px 7px">building</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">Highlight a span, ask why. The file is leased while you talk; accepting feeds the reasoning back to the agent that wrote it.</div>' +
      '    </div>' +
      '    <div class="ab-card ab-fcard" style="padding:26px;display:flex;flex-direction:column;gap:12px">' +
      '      <div style="display:flex;align-items:center;gap:10px"><span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">08</span><span style="font:600 17px/1.3 \'Space Grotesk\',sans-serif;color:#E4E9FB">Incognito that proves itself.</span></div>' +
      '      <span style="align-self:flex-start;font:500 11px/1 \'JetBrains Mono\',monospace;color:#E8B974;border:1px solid #4A3A22;background:#1A1610;border-radius:3px;padding:4px 7px">building</span>' +
      '      <div style="font:400 14px/1.7 \'IBM Plex Sans\',sans-serif;color:#8A93B8;text-wrap:pretty">A session that writes nothing — proven by hashing the disk before and after.</div>' +
      '    </div>' +
      '  </div>' +
      '</div>' +
      '<!-- ============ BENCHMARKS ============ -->' +
      '<div style="width:100%;border-top:1px solid #1A1D2E;background:#0B0B10;display:flex;justify-content:center">' +
      '<div class="ab-sect" style="width:100%;max-width:1080px;padding:96px 32px;display:flex;flex-direction:column;gap:36px;box-sizing:border-box">' +
      '  <div style="display:flex;flex-direction:column;gap:16px;max-width:760px">' +
      '    <span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#565F89;letter-spacing:2px">04 · BENCHMARKS</span>' +
      '    <h2 style="font:700 36px/1.15 \'Space Grotesk\',sans-serif;letter-spacing:-.5px;color:#E4E9FB;margin:0;text-wrap:balance">We publish what we measured, mark what we haven\'t, and never quote a number we can\'t reproduce.</h2>' +
      '    <p style="font:400 14px/1.6 \'IBM Plex Sans\',sans-serif;color:#565F89;margin:0">Full methodology in the repo.</p>' +
      '  </div>' +
      '  <div style="border:1px solid #1F2438;border-radius:12px;overflow-x:auto">' +
      '    <div style="min-width:640px">' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:14px 24px;background:#12141F;font:500 11px/1 \'JetBrains Mono\',monospace;color:#565F89"><span>METRIC · measured today</span><span>VALUE</span><span>HOW MEASURED</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">ASR throughput</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">~18× real-time</span><span style="color:#565F89">Whisper large-v3-turbo, MLX, warm — timed transcription in-session</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">TTS throughput</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">~4× real-time</span><span style="color:#565F89">Kokoro-82M, 24 kHz — timed synthesis in-session</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Interruption stop</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">43 ms blocks</span><span style="color:#565F89">mid-word halt — block size, by construction</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Live transcript latency</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">~2 s + agreed-prefix tail</span><span style="color:#565F89">gate/asr/ttft timing line, every turn</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Time-to-first-token</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">~3 s</span><span style="color:#565F89">API latency; masked by cached ack + orienting phrase, not hidden</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Prompt-cache health</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">11,158 → 75 tokens</span><span style="color:#565F89">turn 1 vs turn 2 written tokens — CLI usage fields, 2026-08-17</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Worker spawn cost</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">$0.0207 first turn</span><span style="color:#565F89">9,026 creation + 18,051 read — measured live spawn, 2026-08-17</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Turn-gate record</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">1,807 decisions</span><span style="color:#565F89">commit/veto/cutoff/wall — ~/.vori/turn-log.jsonl</span></div>' +
      '      <div style="display:grid;grid-template-columns:1.2fr .9fr 1.2fr;padding:15px 24px;border-top:1px solid #171B2C;font:400 13px/1.5 \'IBM Plex Sans\',sans-serif;color:#8A93B8;align-items:baseline"><span style="color:#C0CAF5">Cloud round trips for speech</span><span style="font-family:\'JetBrains Mono\',monospace;font-size:12.5px;color:#9ECE6A">0</span><span style="color:#565F89">by architecture</span></div>' +
      '    </div>' +
      '  </div>' +
      '  <div style="border:1px solid #1F2438;border-radius:12px;overflow-x:auto;position:relative">' +
      '    <div style="min-width:640px">' +
      '      <div style="display:flex;align-items:center;gap:12px;padding:14px 24px;background:#12141F;flex-wrap:wrap"><span style="font:500 11px/1 \'JetBrains Mono\',monospace;color:#565F89">DEFINED, NOT YET RUN</span><span style="font:500 10px/1 \'JetBrains Mono\',monospace;color:#E8B974;border:1px solid #4A3A22;border-radius:999px;padding:4px 9px">benchmarking now — methodology fixed, numbers when we have them</span></div>' +
      '      <div style="display:grid;grid-template-columns:52px 1.1fr 1.6fr;padding:14px 24px;border-top:1px solid #171B2C;font:400 13px/1.55 \'IBM Plex Sans\',sans-serif;opacity:.55;align-items:baseline"><span style="font-family:\'JetBrains Mono\',monospace;color:#7AA2F7">B1</span><span style="color:#C0CAF5">Tokens: voice session vs equivalent typed session</span><span style="color:#565F89">same task list run both ways, same model tier; per-turn cache_read/creation/in/out from the context log; report total tokens and $</span></div>' +
      '      <div style="display:grid;grid-template-columns:52px 1.1fr 1.6fr;padding:14px 24px;border-top:1px solid #171B2C;font:400 13px/1.55 \'IBM Plex Sans\',sans-serif;opacity:.55;align-items:baseline"><span style="font-family:\'JetBrains Mono\',monospace;color:#7AA2F7">B2</span><span style="color:#C0CAF5">Throughput: tasks delivered per hour, voice-orchestrated vs single typed session</span><span style="color:#565F89">fixed backlog of independent tasks; count merged/verified completions per wall-clock hour</span></div>' +
      '      <div style="display:grid;grid-template-columns:52px 1.1fr 1.6fr;padding:14px 24px;border-top:1px solid #171B2C;font:400 13px/1.55 \'IBM Plex Sans\',sans-serif;opacity:.55;align-items:baseline"><span style="font-family:\'JetBrains Mono\',monospace;color:#7AA2F7">B3</span><span style="color:#C0CAF5">Direction overhead: seconds of human attention per delegated task</span><span style="color:#565F89">instrument time between first mention and dispatched worker, voice vs typed</span></div>' +
      '      <div style="display:grid;grid-template-columns:52px 1.1fr 1.6fr;padding:14px 24px;border-top:1px solid #171B2C;font:400 13px/1.55 \'IBM Plex Sans\',sans-serif;opacity:.55;align-items:baseline"><span style="font-family:\'JetBrains Mono\',monospace;color:#7AA2F7">B4</span><span style="color:#C0CAF5">Turn-taking quality: cut-off rate per 100 turns</span><span style="color:#565F89">already logged (cutoff rows / total commits); publish the rolling number</span></div>' +
      '      <div style="display:grid;grid-template-columns:52px 1.1fr 1.6fr;padding:14px 24px;border-top:1px solid #171B2C;font:400 13px/1.55 \'IBM Plex Sans\',sans-serif;opacity:.55;align-items:baseline"><span style="font-family:\'JetBrains Mono\',monospace;color:#7AA2F7">B5</span><span style="color:#C0CAF5">Ack latency: ms from your last word to first Ginu audio</span><span style="color:#565F89">gate + ack timing, target ≤ 1 s (the CHI continuity threshold)</span></div>' +
      '      <div style="display:grid;grid-template-columns:52px 1.1fr 1.6fr;padding:14px 24px;border-top:1px solid #171B2C;font:400 13px/1.55 \'IBM Plex Sans\',sans-serif;opacity:.55;align-items:baseline"><span style="font-family:\'JetBrains Mono\',monospace;color:#7AA2F7">B6</span><span style="color:#C0CAF5">Recovery: % of resumes with zero repeated content</span><span style="color:#565F89">IHBench-style rubric on the salvage/resume log</span></div>' +
      '    </div>' +
      '  </div>' +
      '  <p style="font:400 13px/1.6 \'IBM Plex Sans\',sans-serif;color:#565F89;margin:0;max-width:760px">Methodology is fixed <b style="color:#8A93B8">before</b> the numbers exist so the numbers can\'t be accused of being fitted.</p>' +
      '</div>' +
      '</div>' +
      '<!-- ============ COMPARISON ============ -->' +
      '<div class="ab-sect" style="width:100%;max-width:1080px;padding:96px 32px;display:flex;flex-direction:column;gap:36px;box-sizing:border-box">' +
      '  <div style="display:flex;flex-direction:column;gap:16px">' +
      '    <span style="font:500 12px/1 \'JetBrains Mono\',monospace;color:#565F89;letter-spacing:2px">05 · COMPARISON</span>' +
      '    <h2 style="font:700 36px/1.15 \'Space Grotesk\',sans-serif;letter-spacing:-.5px;color:#E4E9FB;margin:0">Three kinds of "voice" exist. <span style="color:#7AA2F7">Two of them type.</span></h2>' +
      '    <div style="display:flex;gap:24px;font:400 12px/1 \'JetBrains Mono\',monospace;color:#565F89;flex-wrap:wrap"><span style="display:flex;align-items:center;gap:7px"><span style="width:8px;height:8px;border-radius:50%;background:#9ECE6A"></span>has it</span><span style="display:flex;align-items:center;gap:7px"><span style="width:8px;height:8px;border-radius:50%;background:#E8B974"></span>partial / building</span><span style="display:flex;align-items:center;gap:7px"><span style="width:8px;height:8px;border-radius:50%;background:#F7768E"></span>doesn\'t</span></div>' +
      '  </div>' +
      '  <div style="overflow-x:auto;border:1px solid #1F2438;border-radius:12px">' +
      '    <div style="min-width:1000px">' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;background:#12141F;font:500 11.5px/1.45 \'JetBrains Mono\',monospace;color:#8A93B8">' +
      '        <span style="padding:16px 18px"></span>' +
      '        <span style="padding:16px 14px">Dictation layer<br><span style="color:#565F89;font-weight:400">Wispr Flow · Superwhisper · Aqua · VS Code Speech</span></span>' +
      '        <span style="padding:16px 14px">Push-to-talk agent modes<br><span style="color:#565F89;font-weight:400">Claude Code /voice · Mar 2026</span></span>' +
      '        <span style="padding:16px 14px">GPT-Live + Codex<br><span style="color:#565F89;font-weight:400">ChatGPT desktop · Jul 2026</span></span>' +
      '        <span style="padding:16px 14px;color:#7AA2F7;border-left:1px solid #252A44;background:#141828">Ginu</span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">what voice does</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>Types for you</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Dictates a prompt</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Full-duplex talk; concurrent Codex threads</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Full conversation + supervision of multiple agents</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">speech processing</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Mixed local / cloud</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>—</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>Cloud, app-only, no API</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>100% on-device (MLX Whisper + Kokoro + Silero)</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">your mic audio</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Varies</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>—</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>Leaves the machine</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Never leaves the machine</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">voice minutes</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>$8.49–$30/mo</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Included</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>Metered (~15–30 min per 5 h on Plus)</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Free — you pay only the agent\'s tokens</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">agent it drives</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>None — types into anything</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Claude Code, single session</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Codex, inside ChatGPT\'s app</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>The Claude CLI you already run</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">persists between sessions</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>Session-scoped</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>Session-scoped</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Registry, notes, learned rhythm, open loops</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">multiple work streams</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>No</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Yes, within Codex</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Yes — attention model decides what reaches your ears</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">interruption recovery</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Stops talking</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Salvages and resumes; never repeats</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">permission safety</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Claude Code\'s prompts</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Codex sandbox</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Spoken consent per action; irreversible = interrupt</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">review</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Side panel</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Selection-addressed, conversational, lease-enforced</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">remote</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>iOS pairs to desktop app</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Phone → your Mac, WebRTC, bounded</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">privacy mode</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>n/a</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Incognito: provably writes nothing</span></span>' +
      '      </div>' +
      '      <div style="display:grid;grid-template-columns:150px 1fr 1fr 1fr 1.15fr;border-top:1px solid #171B2C;font:400 12.5px/1.55 \'IBM Plex Sans\',sans-serif">' +
      '        <span style="padding:13px 18px;color:#565F89;font-family:\'JetBrains Mono\',monospace;font-size:11px">offline (speech)</span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#E8B974;flex-shrink:0;margin-top:5px"></span><span>Some</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>No</span></span>' +
      '        <span style="padding:13px 14px;color:#6A7396;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#F7768E;flex-shrink:0;margin-top:5px"></span><span>No</span></span>' +
      '        <span style="padding:13px 14px;color:#C0CAF5;border-left:1px solid #252A44;background:#10121C;display:flex;gap:8px"><span style="width:7px;height:7px;border-radius:50%;background:#9ECE6A;flex-shrink:0;margin-top:5px"></span><span>Yes — everything except the model call</span></span>' +
      '      </div>' +
      '    </div>' +
      '  </div>' +
      '  <p style="font:400 15px/1.75 \'IBM Plex Sans\',sans-serif;color:#8A93B8;margin:0;max-width:860px;border-left:2px solid #3B4261;padding-left:20px;text-wrap:pretty">GPT-Live is an end-to-end speech model, and end-to-end models win raw latency — the published benchmark (Full-Duplex-Bench v3) is honest: cascaded pipelines like Ginu\'s scored a <span style="font-style:italic">perfect</span> turn-take rate and the highest latency; end-to-end was faster and interrupted people more. Ginu accepts that trade deliberately and attacks the latency with engineering — cached acknowledgements, orienting openers, hold-lines, an ambient bed — against hard budgets (~1 s to keep your continuity of thought, never &gt;10 s of dead air). And one difference is structural, not tunable: an end-to-end voice model replaces your agent. <b style="color:#E4E9FB">Ginu wraps the one you already have.</b></p>' +
      '</div>' +
      '<!-- ============ RESEARCH STRIP + FOOTER ============ -->' +
      '<div style="width:100%;border-top:1px solid #1A1D2E;background:#0B0B10;display:flex;justify-content:center">' +
      '<div class="ab-sect" style="width:100%;max-width:1080px;padding:56px 32px 72px;display:flex;flex-direction:column;gap:32px;box-sizing:border-box">' +
      '  <div style="font:400 12px/2 \'JetBrains Mono\',monospace;color:#565F89;text-wrap:pretty">RESEARCH GROUNDING — ChipChat: Apple\'s streaming MLX cascade, sub-second on-device (arXiv:2509.00078) · Full-Duplex-Bench v3: the cascade tradeoff, measured (arXiv:2604.04847) · Moshi: the end-to-end counterpoint (arXiv:2410.00037) · IHBench: the interruption-recovery rubric Ginu builds to (arXiv:2606.19595) · CHI latency thresholds: the 0.1 s / 1 s / 10 s budget (arXiv:2604.06183)</div>' +
      '  <div style="font:400 12px/2 \'JetBrains Mono\',monospace;color:#3B4261">MARKET SOURCES — <a href="https://www.digitalapplied.com/blog/ai-dictation-tools-2026-wispr-superwhisper-compared">dictation-tier comparison</a> · <a href="https://code.visualstudio.com/docs/configure/accessibility/voice">VS Code voice docs</a> · <a href="https://techcrunch.com/2026/03/03/claude-code-rolls-out-a-voice-mode-capability/">Claude Code /voice — TechCrunch</a> · <a href="https://venturebeat.com/orchestration/agentic-coding-goes-hands-free-as-openai-brings-gpt-lives-full-duplex-voice-control-to-codex-and-chatgpt-on-the-desktop">GPT-Live + Codex — VentureBeat</a> · <a href="https://www.digitalapplied.com/blog/chatgpt-voice-desktop-codex-hands-free-agentic-coding">GPT-Live desktop details</a></div>' +
      '  <div style="display:flex;align-items:center;justify-content:space-between;border-top:1px solid #171B2C;padding-top:32px;gap:24px;flex-wrap:wrap">' +
      '    <pre style="margin:0;font:500 12px/1.4 \'JetBrains Mono\',monospace;color:#565F89">[ <span style="color:#9ECE6A">o_o</span> ]<br><span style="color:#9ECE6A">.:|||:.</span><br><span style="color:#7AA2F7">v o r i</span></pre>' +
      '    <span style="font:400 12px/1 \'JetBrains Mono\',monospace;color:#3B4261">voice-first orchestration for coding agents · all local via MLX on Apple Silicon</span>' +
      '  </div>' +
      '</div>' +
      '</div>' +
      '</div>';
  }

  // ---------- coming soon --------------------------------------------------
  function renderSoon(name, face, desc) {
    $('#main').innerHTML = '<div class="screen"><div class="soon-wrap">' +
      '<span class="face" style="font:700 16px var(--mono)">' + face + '</span>' +
      '<span class="nm">' + name + ' <span class="soon-pill">soon</span></span>' +
      '<span class="desc">' + desc + '</span></div></div>';
  }

  // ---------- floating pill + chat window ---------------------------------
  function buildPill() {
    const pill = $('#pill');
    pill.innerHTML =
      '<span class="face js-face">◉‿◉</span>' +
      '<span class="mode-name" title="named-only — ' + MUTE_HINT + '">named-only</span>' +
      meterHTML(10).replace('js-meter', 'js-meter') +
      '<span class="sep"></span>' +
      '<button class="pbtn js-micbtn" data-cmd="mic" title="mic mute">' + IC.mic + '</button>' +
      '<button class="pbtn js-spkbtn" data-cmd="speaker" title="speaker mute">' + IC.spk + '</button>' +
      '<button class="pbtn chat" data-cmd="chat" title="chat">' + IC.chat + '</button>' +
      '<span class="drag" title="drag">⋮⋮</span>';
    restorePillPos();
    makeDraggable(pill, pill.querySelector('.drag'), pos => { view.pillPos = pos; saveView(); });
  }
  function restorePillPos() {
    const pill = $('#pill');
    if (!view.pillPos) return;
    const w = pill.offsetWidth || 240, h = pill.offsetHeight || 40;
    const x = Math.min(Math.max(0, view.pillPos.x), Math.max(0, innerWidth - w - 8));
    const y = Math.min(Math.max(0, view.pillPos.y), Math.max(0, innerHeight - h - 8));
    pill.style.left = x + 'px'; pill.style.top = y + 'px';
    pill.style.right = 'auto'; pill.style.bottom = 'auto';
  }
  window.addEventListener('resize', restorePillPos);
  function makeDraggable(el, handle, onDone) {
    let sx = 0, sy = 0, ox = 0, oy = 0, dragging = false;
    handle.addEventListener('pointerdown', e => {
      dragging = true;
      const r = el.getBoundingClientRect();
      sx = e.clientX; sy = e.clientY; ox = r.left; oy = r.top;
      handle.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    handle.addEventListener('pointermove', e => {
      if (!dragging) return;
      const x = Math.min(Math.max(0, ox + e.clientX - sx), innerWidth - el.offsetWidth);
      const y = Math.min(Math.max(0, oy + e.clientY - sy), innerHeight - el.offsetHeight);
      el.style.left = x + 'px'; el.style.top = y + 'px';
      el.style.right = 'auto'; el.style.bottom = 'auto';
    });
    handle.addEventListener('pointerup', () => {
      if (!dragging) return;
      dragging = false;
      const r = el.getBoundingClientRect();
      if (onDone) onDone({ x: r.left, y: r.top });
    });
  }
  function buildChatWin() {
    const cw = $('#chatwin');
    cw.innerHTML =
      '<div class="cw-head"><span class="face js-face">◉‿◉</span><span class="nm">Ginu</span>' +
      '<span class="st js-facestatus">listening</span><button class="x" data-cmd="chat">✕</button></div>' +
      '<div class="cw-lines" id="cw-lines"></div>' +
      '<div class="cw-input"><div class="box"><input id="cw-say" placeholder="Type to Ginu…"></div>' +
      '<button class="btn-primary btn" data-cmd="cw-send">Send</button></div>';
    $('#cw-say').addEventListener('keydown', e => { if (e.key === 'Enter') cwSend(); });
    cw.hidden = !view.chatOpen;
  }
  function cwSend() {
    const inp = $('#cw-say');
    if (!inp.value.trim()) return;
    act('say', { text: inp.value.trim() });
    inp.value = '';
  }
  function fillChatWin() {
    const el = $('#cw-lines'); if (!el || $('#chatwin').hidden) return;
    const c = slice('conversation');
    const rows = [];
    for (const ln of (c.lines || []).slice(-6)) {
      if (ln.kind === 'you' || ln.kind === 'barge') rows.push('<div class="cw-you">' + esc(ln.text) + '</div>');
      else if (ln.kind === 'claude') rows.push('<div class="cw-vori">' + esc(ln.text) + '</div>');
      else rows.push('<div class="cw-dim">— ' + esc(ln.text) + ' —</div>');
    }
    if (c.speaking && c.speaking.text) rows.push('<div class="cw-vori">' + esc(c.speaking.text) + '</div>');
    el.innerHTML = rows.join('');
    el.scrollTop = el.scrollHeight;
  }
  function toggleChat() {
    view.chatOpen = !view.chatOpen; saveView();
    $('#chatwin').hidden = !view.chatOpen;
    if (view.chatOpen) { fillChatWin(); updateAmbient(); }
  }

  // ---------- remote gate (mobile-remote states as routes) ----------------
  function renderRemoteGate() {
    const rg = $('#remote');
    rg.hidden = false;
    $('#nav').style.display = 'none';
    $('#main').style.display = 'none';
    $('#pill').hidden = true;
    if (rgState === 'connect') {
      rg.innerHTML = '<div class="rg-center">' + LOGO_PRE +
        '<div class="rg-code">' + Array.from({ length: 6 }, (_, i) =>
          '<input maxlength="1" inputmode="numeric" autocomplete="one-time-code" aria-label="passcode digit ' + (i + 1) + '" data-i="' + i + '">').join('') + '</div>' +
        '<button class="rg-connect" data-cmd="rg-connect">Connect</button></div>';
      $$('.rg-code input', rg).forEach(inp => {
        inp.addEventListener('input', () => {
          if (inp.value && +inp.dataset.i < 5) $('.rg-code input[data-i="' + (+inp.dataset.i + 1) + '"]', rg).focus();
        });
      });
      $('.rg-code input', rg).focus();
    } else if (rgState === 'loading') {
      rg.innerHTML = '<div class="rg-center"><span class="face" data-tone="amber" style="font:700 22px var(--mono);color:var(--amber)">◕‿◕</span>' +
        '<div class="rg-bar"><div class="bg"></div><div class="fg"></div></div>' +
        '<span class="rg-line">negotiating WebRTC…</span></div>';
      setTimeout(() => { if (rgState === 'loading') { rgState = 'remote'; renderRemoteGate(); } }, 1400);
    } else if (rgState === 'dropped') {
      rg.innerHTML = '<div class="rg-center"><span style="font:700 22px var(--mono);color:var(--red)">✕_✕</span>' +
        '<span style="font:500 14px/1 var(--sans);color:var(--t1)">Session dropped</span>' +
        '<span class="rg-line">remote.state: dropped · audio paused</span>' +
        '<button class="rg-connect" style="width:200px" data-cmd="rg-reconnect">Reconnect</button></div>';
    } else { // session view
      const s = slice('session');
      noteSession(s);
      rg.innerHTML =
        '<div class="rg-head"><span class="face js-face">◉‿◉</span>' +
        '<span class="cd">◍ <span class="js-remoteclock">' + fmtClock(remoteNow()) + '</span> left</span></div>' +
        '<div class="rg-conv" id="rg-conv"></div>' +
        '<div class="rg-dots"><button class="on"></button><button></button><button></button></div>' +
        '<div class="rg-controls">' + meterHTML(22) +
        '<div class="rg-bigbtns">' +
        '<button class="rg-big js-micbtn" data-cmd="mic">' + IC.mic + '<span class="cap">mic</span></button>' +
        '<button class="rg-big js-spkbtn" data-cmd="speaker">' + IC.spk + '<span class="cap">speaker</span></button>' +
        '<button class="rg-big danger" data-cmd="rg-disconnect"><span class="sym" style="font:600 13px var(--mono)">⏻</span><span class="cap">disconnect</span></button>' +
        '</div></div>';
      S.subsRoute = {};
      bindR('conversation', () => {
        const el = $('#rg-conv');
        if (el) { el.innerHTML = convHTML(slice('conversation'), true); el.scrollTop = el.scrollHeight; }
      });
      bindR('session', () => { noteSession(slice('session')); syncMuteBtns(slice('session')); });
      render('conversation'); render('session');
      updateAmbient();
    }
  }

  // ---------- fixture-mode acts (mutate local state) ----------------------
  function fixtureAct(name, p) {
    const st = S.state;
    switch (name) {
      case 'mic_mute':
        st.session.mic_attention = p.on ? 'text' : 'voice';
        st.session.activity = p.on ? 'muted' : 'listening';
        render('session'); updateAmbient();
        toast(p.on ? '✕ mic muted — named-only' : '◉ mic live');
        break;
      case 'speaker_mute':
        st.session.speaker_muted = !!p.on;
        render('session');
        toast(p.on ? 'speaker muted' : 'speaker live');
        break;
      case 'approve':
      case 'deny':
      case 'always': {
        const asked = (st.permissions.pending || []).filter(x => x.agent === p.agent)[0];
        st.permissions.pending = (st.permissions.pending || []).filter(x => x.agent !== p.agent);
        st.attention.queue = (st.attention.queue || []).filter(x => !(x.tag === p.agent && x.ref === 'permission'));
        const verb = name === 'deny' ? 'declined' : 'approved';
        st.conversation.lines.push({ kind: 'event', text: 'permission ' + verb + " — '" + p.agent + "'" });
        // The confirmation is part of the grant, in fixture mode too: the
        // demo must not show a friendlier story than the live path does.
        // "server" only widens if this ask actually has one — the fixture
        // narrows exactly like the gate does, so the demo can't tell a
        // friendlier story than the live path.
        const wide = name === 'always' && p.scope === 'server' && asked && asked.can_always_server;
        let grantWord = '';
        if (name === 'always' && asked && asked.can_always) {
          if (wide) {
            st.permissions.server_grants = (st.permissions.server_grants || []).concat([asked.server]);
            grantWord = 'all ' + asked.server + ' tools';
            st.conversation.lines.push({ kind: 'event', text: 'standing grant: EVERY tool from the ' + asked.server + ' server now runs without asking, including ones it has not used yet' });
          } else {
            st.permissions.tool_grants = (st.permissions.tool_grants || []).concat([asked.tool]);
            grantWord = asked.tool_label || asked.tool;
            st.conversation.lines.push({ kind: 'event', text: 'standing grant: ' + asked.tool + ' now runs without asking — that tool alone' });
          }
        }
        render('permissions'); render('attention'); render('conversation');
        toast(name === 'deny' ? '✕ declined — ' + p.agent
          : grantWord ? '∞ always allowing ' + grantWord
          : '✓ approved — ' + p.agent);
        break;
      }
      case 'say':
        st.conversation.lines.push({ kind: 'you', text: p.text });
        render('conversation'); fillChatWin();
        break;
      case 'agent_send': {
        const a = (st.agents.agents || {})[p.label];
        if (a) { a.tail = (a.tail || []).concat(['⟩ you  ' + p.text]); render('agents'); }
        break;
      }
      case 'set_voice': st.settings.voice = p.voice; render('settings'); break;
      case 'play_sample': toast('▶ playing sample — ' + p.voice); break;
      case 'set_speed': {
        const sp = st.settings.speed;
        sp.current = Math.min(sp.max, Math.max(sp.min, Math.round((sp.current + p.delta * sp.step) * 10) / 10));
        render('settings');
        break;
      }
      case 'set_tone': st.settings.tone = p.tone; render('settings'); break;
      case 'set_eagerness': st.settings.adaptive.eagerness = p.value; break;
      case 'profile_set': {
        const f = (st.profile.fields || []).find(x => x.key === p.key);
        if (f) f.value = p.value;
        else st.profile.fields.push({ key: p.key, value: p.value, learned: 'edited here' });
        render('profile');
        break;
      }
      case 'profile_delete':
        st.profile.fields = (st.profile.fields || []).filter(x => x.key !== p.key);
        render('profile');
        break;
      case 'memory_delete': {
        // p.line is a 1-based line number (the backend act's contract);
        // fixture entries carry .line when server-shaped, else index+1
        const es = memEntries(p.name);
        const i = es.findIndex((e, idx) => (e.line || idx + 1) === p.line);
        if (i >= 0) es.splice(i, 1);
        render('memory_meta');
        break;
      }
      case 'memory_add': {
        const es = memEntries(p.name);
        es.push({ text: p.text });
        render('memory_meta');
        break;
      }
      case 'review_open': {
        const R = (window.VORI_FIXTURE_EXTRA || {}).review;
        if (!R) break;
        st.review = st.review || {};
        st.review.active = {
          id: 'rev_3', agent: p.agent, base_version: R.base_version,
          files: R.files, selection: null, rewritten: [],
          opened_at: Date.now() / 1000,
        };
        st.review.lease_paths = R.files.map(f => f.path);
        reviewOpened(st.review.active);
        break;
      }
      case 'review_file': {
        const R = (window.VORI_FIXTURE_EXTRA || {}).review;
        const f = R && (R.files || []).find(x => x.path === p.path);
        if (rev && f) { rev.texts[p.path] = { kind: f.kind, text: R.texts[p.path] }; fillReviewPane(); }
        break;
      }
      case 'review_select': {
        const a = (st.review || {}).active;
        if (!a) break;
        a.selection = { path: p.path, start_line: p.start, end_line: p.end };
        st.conversation.lines.push({ kind: 'system', text: 'anchored to ' + p.path + ' : ' + p.start + '–' + p.end });
        render('review'); render('conversation');
        // vori answers, then rewrites the anchored span — the rewritten-cue demo
        setTimeout(() => {
          if (!(st.review || {}).active) return;
          st.conversation.lines.push({ kind: 'claude', text: 'That loop can lean on the session backoff instead of a magic constant — rewriting it now.' });
          render('conversation');
        }, 1200);
        setTimeout(() => fixtureRewrite(p.path, p.start, p.end), 2600);
        break;
      }
      case 'review_rewrite': fixtureRewrite(p.path, p.start, p.end, p.text); break;
      case 'review_accept':
        st.review = { active: null, lease_paths: [] };
        st.conversation.lines.push({ kind: 'event', text: 'review accepted' + (p.summary ? ' — “' + p.summary + '”' : '') });
        render('review'); render('conversation');
        break;
      case 'review_abandon':
        st.review = { active: null, lease_paths: [] };
        st.conversation.lines.push({ kind: 'event', text: 'review abandoned — worktree kept' });
        render('review'); render('conversation');
        break;
      case 'navigate_report': break;
      default: break;
    }
  }
  // fixture-mode review mutations: rewrite the stored text plausibly and note
  // the span in review.active.rewritten (the app refetches off that patch)
  function fixtureRewrite(path, start, end, text) {
    const st = S.state;
    const R = (window.VORI_FIXTURE_EXTRA || {}).review;
    const a = (st.review || {}).active;
    if (!R || !a) return;
    const f = (R.files || []).find(x => x.path === path);
    if (!f) return;
    const lines = text != null ? text.split('\n')
      : fixtureTweak(fixExtractLines(R.texts[path], f.kind, start, end));
    R.texts[path] = fixSpliceLines(R.texts[path], f.kind, start, end, lines);
    a.rewritten = (a.rewritten || []).concat([{ path: path, start_line: start, end_line: end, at: Date.now() / 1000 }]);
    render('review');
  }
  function fixDiffRowsIn(rows, start, end) {
    // indices of display rows whose new-file line number falls in [start, end]
    let n = 0; const idx = [];
    for (let i = 0; i < rows.length; i++) {
      const r = rows[i];
      if (r.startsWith('@@')) { const m = r.match(/\+(\d+)/); if (m) n = +m[1] - 1; continue; }
      if (r.startsWith('+++') || r.startsWith('---') || r.startsWith('diff ') || r.startsWith('index ') || r.startsWith('-')) continue;
      n++;
      if (n >= start && n <= end) idx.push(i);
    }
    return idx;
  }
  function fixExtractLines(txt, kind, start, end) {
    const rows = txt.split('\n');
    if (kind === 'document') return rows.slice(start - 1, end);
    return fixDiffRowsIn(rows, start, end).map(i => rows[i].replace(/^[+ ]/, ''));
  }
  function fixSpliceLines(txt, kind, start, end, lines) {
    const rows = txt.split('\n');
    if (kind === 'document') { rows.splice(start - 1, end - start + 1, ...lines); return rows.join('\n'); }
    const idx = fixDiffRowsIn(rows, start, end);
    if (!idx.length) return txt;
    rows.splice(idx[0], idx.length, ...lines.map(l => '+' + l));
    return rows.join('\n');
  }
  function fixtureTweak(lines) {
    let changed = false;
    const out = lines.map(l => {
      const v = l.replace('range(3)', 'range(self.max_retries)')
                 .replace('0.2 * (attempt + 1)', 'self._backoff(attempt)');
      if (v !== l) changed = true;
      return v;
    });
    if (!changed && out.length) out[0] += '   # reviewed with Ginu';
    return out;
  }

  // ---------- click delegation --------------------------------------------
  document.addEventListener('click', e => {
    const t = e.target.closest('[data-cmd]');
    if (!t) return;
    const c = t.dataset;
    // let inner buttons win over the tile's open action
    if (c.cmd !== 'agent-detail' && t.closest('[data-cmd="agent-detail"]') !== t) e.stopPropagation();
    switch (c.cmd) {
      case 'nav': go(c.route); break;
      case 'collapse': view.navCollapsed = !view.navCollapsed; saveView(); syncNavChrome(routeFromHash().name); break;
      case 'approve': act('approve', { agent: c.agent }); break;
      case 'deny': act('deny', { agent: c.agent }); break;
      case 'always': act('always', { agent: c.agent, scope: c.scope || 'tool' }); break;
      case 'open-scratch': view.scratchAgent = c.agent; saveView(); go('dashboard'); renderRoute(); break;
      case 'close-scratch': view.scratchAgent = null; saveView(); renderRoute(); break;
      case 'agents-tab': view.agentsTab = c.tab; saveView(); renderRoute(); break;
      case 'agents-mode': view.viewMode = c.mode; saveView(); renderRoute(); break;
      case 'density': view.density = +c.d; saveView(); renderRoute(); break;
      case 'agent-detail': go('agent/' + encodeURIComponent(c.agent)); break;
      case 'answer': go('agent/' + encodeURIComponent(c.agent)); break;
      case 'cancel-task': toast('cancel task is not wired in this build'); break;
      case 'respawn': toast('respawn is not wired in this build'); break;
      case 'archive': toast('archive lands with the state/27 backend'); break;
      case 'review-changes': openReview(c.agent); break;
      case 'rev-tab': if (rev) { rev.tab = c.path; rev.abandonArm = false; fillReviewPane(); } break;
      case 'rev-ask': {
        if (!rev) break;
        act('review_select', { path: rev.tab, start: +t.dataset.start, end: +t.dataset.end });
        t.hidden = true;
        try { window.getSelection().removeAllRanges(); } catch (err) {}
        const inp = $('#rev-say'); if (inp) inp.focus();
        break;
      }
      case 'rev-accept': {
        if (!rev) break;
        rev.accepting = true; rev.abandonArm = false; fillReviewPane();
        const i = $$('.rev-sum').find(x => x.offsetParent); if (i) i.focus();
        break;
      }
      case 'rev-accept-cancel': if (rev) { rev.accepting = false; fillReviewPane(); } break;
      case 'rev-accept-send': revAcceptSend(); break;
      case 'rev-abandon':
        if (!rev) break;
        if (!rev.abandonArm) { rev.abandonArm = true; fillReviewPane(); }
        else { act('review_abandon', {}); closeReview('✕ review abandoned'); }
        break;
      case 'rev-defer': closeReview('deferred to desk'); break;
      case 'agent-send': sendAgentPrompt(c.agent); break;
      case 'mic': { const s = slice('session'); act('mic_mute', { on: !(s.mic_attention === 'text' || s.activity === 'muted') }); break; }
      case 'speaker': { const s = slice('session'); act('speaker_mute', { on: !s.speaker_muted }); break; }
      case 'chat': toggleChat(); break;
      case 'cw-send': cwSend(); break;
      case 'say-send': sendSay(); break;
      case 'set-voice': act('set_voice', { voice: c.voice }); break;
      case 'play-sample': act('play_sample', { voice: c.voice }); break;
      case 'speed': act('set_speed', { delta: +c.delta }); break;
      case 'tone': act('set_tone', { tone: c.tone }); break;
      case 'theme': view.theme = c.theme; saveView(); applyTheme(); renderRoute(); break;
      case 'profile-edit': profEditing = c.key; fillProfile(); break;
      case 'prof-save': saveProfileEdit(c.key); break;
      case 'profile-del': act('profile_delete', { key: c.key }); break;
      case 'mem-file': memSel = c.name; memEditing = null; fillMemory(); break;
      case 'mem-del': {
        const es = memEntries(c.name), en = es[+c.i];
        if (en) act('memory_delete',
                    { name: c.name, line: en.line || (+c.i + 1) });
        fillMemEntries();
        break;
      }
      case 'mem-edit': memEditing = { name: c.name, i: +c.i }; fillMemEntries();
        { const inp = $('#mem-edit-input'); if (inp) { inp.focus();
            inp.addEventListener('keydown', ev => { if (ev.key === 'Enter') memSaveEdit(c.name, +c.i); }); } }
        break;
      case 'mem-edit-save': memSaveEdit(c.name, +c.i); break;
      case 'rg-connect': rgState = 'loading'; renderRemoteGate(); break;
      case 'rg-disconnect': rgState = 'dropped'; renderRemoteGate(); break;
      case 'rg-reconnect': rgState = 'loading'; renderRemoteGate(); break;
      default: break;
    }
  });
  function memSaveEdit(name, i) {
    const inp = $('#mem-edit-input');
    const es = memEntries(name);
    const old = es[i];
    if (inp && old) {
      const nv = inp.value.trim();
      if (nv && nv !== old.text) {
        // edit = delete + add, both real acts (spec §8.1)
        act('memory_delete', { name: name, line: old.line || (i + 1) });
        act('memory_add', { name: name, text: nv });
      }
    }
    memEditing = null;
    fillMemEntries();
  }

  // ---------- global bindings ---------------------------------------------
  bindG('session', s => { noteSession(s); fillNavGlobals(); syncMuteBtns(s || {}); updateAmbient(); });
  bindG('attention', fillNavGlobals);
  bindG('conversation', fillChatWin);

  // ---------- boot ---------------------------------------------------------
  applyTheme();
  buildNav();
  buildPill();
  buildChatWin();
  if (view.lastRoute && !location.hash && !qs.get('route')) {
    location.hash = '#/' + view.lastRoute;   // dead agent refs fall back inside renderRoute
  }
  setInterval(tick, 1000);

  if (FIX && window.voriFixtureFeed) {
    window.voriFixtureFeed({
      init(st) { for (const k in st) S.state[k] = st[k]; renderRoute(); for (const k in st) render(k); },
      patch(sl, data) { applyPatch(sl, data); },
      stream(kind, payload) {
        if (kind === 'level') onLevel(payload);
        else if (kind === 'tail') onTail(payload);
        else onLine(payload);
      },
      get(sl) { return S.state[sl]; },
    });
  } else {
    renderRoute();
    connectWS();
  }
  if (FIX && qs.get('review') === '1') {
    // fixture trigger: land straight in the review on the finished agent
    setTimeout(() => { if (!rev) openReview('backchannel'); }, 600);
  }
})();
