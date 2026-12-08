/* vori/web/fixtures.js — fixture data from vori/state/fixtures.py translated
   field-for-field, plus the tiny fake feed used by index.html?fixtures=1.
   The feed: level events at 12 Hz cycling idle → user-speaking (real synthetic
   amplitude curve) → thinking → speaking; one tail line per second for the
   running agent; a permission_ask patch after 5 s. */
(function () {
  'use strict';

  // ---- the ten slices, faithful to vori/state/fixtures.py -----------------
  const FIXTURES = {
    session: {
      mode: 'normal', mic_attention: 'voice', incognito: false,
      activity: 'listening', activity_detail: 'Edit 3.2s',
      transport: 'local',
      remote: { state: 'connected', capability: 'display',
                remaining_s: 5460, peer_columns: 40 },
      started_at: 1787653211.4, duration_s: 8061,
      model: 'claude-opus-5', permission_mode: 'bypassPermissions',
      cpu_pct: 23.4, mem_pct: 61.0, speaker_muted: false,
      pairing: { url: 'https://mac.local:8787?t=SECRET', passcode: '041732' },
    },

    conversation: {
      lines: [
        { kind: 'you', text: 'how far along is the auth refactor?' },
        { kind: 'claude', text: 'The worker finished the token path — two files changed, tests green.' },
        { kind: 'event', text: "worker 'auth-refactor' finished" },
        { kind: 'barge', text: 'wait, which tests?' },
        { kind: 'system', text: 'resumed after 12 minutes away' },
      ],
      pending: ['The retry wrapper is next.', 'Then the integration test.'],
      speaking: { text: 'The worker finished the token path.', spoken_chars: 21 },
      partial: 'so what I want is',
      turn_active: true,
      turn_tools: ['reading session.py', 'searching for CFG'],
      turn_count: 41,
    },

    agents: {
      agents: {
        backchannel: {
          label: 'backchannel', role: 'specialist', status: 'finished',
          model: 'sonnet',
          task: 'Investigate a real bug from a live voice session: background speech was accepted as a user turn…',
          session_id: 'f5a55d08-2c01-47f3-aa25-7ad9a456eceb',
          pid: 48112,
          worktree_path: '~/.vori/worktrees/backchannel',
          base_branch: 'interface', base_commit: '8ae45ee',
          spawned_at: 1787117599.8, updated_at: 1787118866.5,
          tool_uses: 48, blocked_since: 0.0, question: '',
          summary: 'Background speech got accepted because the owner-verification gate is turned off and nothing checks if the audio was addressed to the system.',
          tail: [
            '⟩ Bash  git -C ~/.vori/worktrees/backchannel status --short',
            'Reading session.py to trace the barge path.',
            '⟩ Edit  vori/ears.py  +12 −3',
          ],
        },
        tickets: {
          label: 'tickets', role: 'analyst', status: 'blocked',
          model: 'sonnet', task: 'Sweep the open tickets…',
          session_id: 'aa00…', pid: 48544,
          worktree_path: '~/.vori/worktrees/tickets',
          base_branch: 'interface', base_commit: '8ae45ee',
          spawned_at: 1787268000.0, updated_at: 1787268310.4,
          tool_uses: 12, blocked_since: 1787268310.4,
          question: 'permission to delete outside the workspace: /tmp/vori90',
          summary: '', tail: ['⟩ Bash  rm -rf /tmp/vori90'],
        },
      },
      scratchpad: { agent: 'backchannel', opened_at: 1787268400.0 },
    },

    attention: {
      queue: [
        { text: "the 'auth-refactor' task needs permission to force-push to main",
          source: 'task', priority: 90, tag: 'auth-refactor',
          ref: 'permission', queued_at: 1787653905.5, expires_at: null },
        { text: "the 'tickets' task is blocked and needs an answer",
          source: 'task', priority: 32, tag: 'tickets',
          ref: 'blocked', queued_at: 1787653850.0, expires_at: null },
        { text: "the 'echo' task finished", source: 'task', priority: 12,
          tag: 'echo', ref: '', queued_at: 1787653860.0,
          expires_at: 1787654100.0 },
      ],
      awaiting_answer: true,
      pending_consent: { label: 'auth-refactor', obj: 'force-push to main' },
      pacing: { gap_s: 11.0, nudge_gap_s: 45.0, unanswered: 0,
                muted: false, silent_until: 0.0 },
    },

    permissions: {
      pending: [{
        agent: 'auth-refactor', action_class: 'push',
        obj: 'push to origin main', irreversible: true,
        asked_at: 1787653905.5,
        tool_input: { command: 'git push origin main' },
        tool: 'Bash', can_always: false, tool_label: 'Bash',
        server: '', can_always_server: false,
        restorable: false,
      }, {
        // The other half of the permission story: a named tool whose danger
        // IS its name, so the card offers the third option. Irreversible
        // push above, always-allowable browser tool here — the two cards
        // side by side are the whole rule, visible.
        agent: 'perf-check', action_class: 'unknown',
        obj: 'use the chrome devtools list console messages tool',
        irreversible: false,
        asked_at: 1787653930.0,
        tool_input: {},
        tool: 'mcp__chrome-devtools__list_console_messages',
        can_always: true,
        tool_label: 'chrome devtools list console messages',
        server: 'chrome-devtools', can_always_server: true,
        restorable: false,
      }],
      standing_grants: ['shell', 'outside'],
      server_grants: [], tool_grants: [],
      mode: 'bypassPermissions',
    },

    review: {
      active: {
        id: 'rev_3', agent: 'auth-refactor',
        files: [{ path: 'vori/session.py', kind: 'diff' },
                { path: 'docs/auth-notes.md', kind: 'document' }],
        selection: { path: 'vori/session.py',
                     start_line: 2917, end_line: 2928 },
        base_version: '8ae45ee', opened_at: 1787653900.0,
      },
      lease_paths: ['vori/session.py', 'docs/auth-notes.md'],
      lease_id: 'lease-4f9c2b7d1e',
    },

    memory_meta: {
      files: [
        { name: 'session.md', kind: 'session note', lines: 184,
          updated_at: 1787653100.0,
          provenance: 'written during sessions, one line per event' },
        { name: 'continuity.md', kind: 'continuity note', lines: 3,
          updated_at: 1787610000.0,
          provenance: 'composed by Ginu after the 20 Aug evening session' },
      ],
      incognito: false,
    },

    settings: {
      voice: 'af_heart',
      speed: { current: 1.3, default: 1.2, min: 0.7, max: 1.6, step: 0.1 },
      tone: 'warm', verbosity: 'normal', diagnostics: false,
      ui: { components: false, panels: true },
      keyboard: [
        { keys: 'ctrl-G', action: 'mute / unmute', advertised: true },
        { keys: 'ctrl-L', action: 'cycle verbosity', advertised: true },
        { keys: 'ctrl-P', action: 'cycle permission mode', advertised: true },
        { keys: 'ctrl-O', action: 'cycle model', advertised: true },
        { keys: 'ctrl-R', action: 'reset display', advertised: true },
        { keys: 'ctrl-D', action: 'quit', advertised: true },
        { keys: 'f4', action: 'mute toggle', advertised: false },
      ],
      model: '', worker_model: '',
      adaptive: { eagerness: 0.8, pause_floor_ms: 1240.9,
                  pause_floor_prior_ms: 1240.9 },
      provenance: {
        voice: 'instructable', speed: 'instructable', tone: 'instructable',
        'adaptive.eagerness': 'adaptive', 'adaptive.pause_floor_ms': 'adaptive',
      },
    },

    profile: {
      fields: [
        { key: 'name', value: 'Alex', learned: 'first run' },
        { key: 'role', value: 'software engineer', learned: 'first run' },
        { key: 'current_work', value: 'ginu — a voice orchestrator',
          learned: 'first run' },
        { key: 'timezone', value: 'America/Denver', learned: 'first run' },
        { key: 'wake_word', value: 'Ginu', learned: 'default' },
      ],
    },

    machine: {
      input_device: 'MacBook Microphone',
      output_device: 'MacBook Speakers',
      device_pair: 'MacBook Speakers → MacBook Microphone',
      coupled: true,
      audio_health: { watchdog: 'ok', aec: 'ok' },
      wakelock_reasons: ['voice session', 'background tasks'],
    },
  };

  // ---- fixture-mode extras (not in fixtures.py) ---------------------------
  // A running agent so the one-line-per-second tail feed has someone to talk
  // about (the fixture set has only finished + blocked), and reader entries
  // for the memory screen (memory_meta carries file metadata only).
  const EXTRA = {
    runningAgent: function (now) {
      return {
        label: 'auth-refactor', role: 'specialist', status: 'running',
        model: 'opus',
        task: 'Refactor the token path and retry wrapper in the auth module, keeping the public API stable.',
        session_id: 'c91b7a55-88e2-40cf-9f1d-2ab0d7e41f06',
        pid: 48231,
        worktree_path: '~/.vori/worktrees/auth-refactor',
        base_branch: 'interface', base_commit: '8ae45ee',
        spawned_at: now - 18 * 60, updated_at: now,
        tool_uses: 31, blocked_since: 0.0, question: '',
        summary: '',
        tail: [
          '⟩ Bash  pytest tests/auth -q',
          'Wrapping the refresh call in retry.',
          '⟩ Edit  vori/auth.py  +31 −9',
        ],
      };
    },
    tailLines: [
      '⟩ Read  vori/auth.py',
      'Tracing the refresh path before touching it.',
      '⟩ Bash  pytest tests/auth -q',
      '12 passed in 3.4s',
      '⟩ Edit  vori/auth.py  +31 −9',
      'Wrapping the refresh call in retry.',
      '⟩ Bash  git -C ~/.vori/worktrees/auth-refactor diff --stat',
      'Two files changed; the public API is untouched.',
      '⟩ Edit  tests/auth/test_token.py  +18 −2',
      'The integration test covers the expiry race now.',
    ],
    // Review fixture (design 1d): the diff the mock shows — the gate moved
    // before turn acceptance plus the retry hunk — and the notes document.
    // fixtureAct mutates texts in place when Ginu rewrites a span.
    review: {
      base_version: '8ae45ee',
      files: [
        { path: 'vori/session.py', kind: 'diff' },
        { path: 'docs/auth-notes.md', kind: 'document' },
      ],
      texts: {
        'vori/session.py':
          'diff --git a/vori/session.py b/vori/session.py\n' +
          'index 8ae45ee..3f19c2d 100644\n' +
          '--- a/vori/session.py\n' +
          '+++ b/vori/session.py\n' +
          '@@ -2913,6 +2913,15 @@ class Session:\n' +
          '     def accept_turn(self, audio, meta):\n' +
          '         if not audio:\n' +
          '             return None\n' +
          '-        if self.gate_enabled:\n' +
          '-            self.verify_owner(audio)\n' +
          '+        # the fix: gate before turn acceptance\n' +
          '+        self.verify_owner(audio)   # gate always on\n' +
          '+        for attempt in range(3):\n' +
          '+            try:\n' +
          '+                return self._route(audio, meta)\n' +
          '+            except TokenExpired:\n' +
          '+                self.refresh_token()\n' +
          '+                continue\n' +
          '+            except RouteBusy:\n' +
          '+                time.sleep(0.2 * (attempt + 1))\n' +
          '+                continue\n' +
          '         return None',
        'docs/auth-notes.md':
          '# Auth notes\n' +
          '\n' +
          'Why the gate moved\n' +
          '------------------\n' +
          'Background speech was accepted as a user turn because\n' +
          'verify_owner() only ran when gate_enabled was set — and the\n' +
          'cold-session path never set it.\n' +
          '\n' +
          'The fix\n' +
          '-------\n' +
          'The gate now runs unconditionally, before turn acceptance.\n' +
          'Routing failures retry three times: token expiry refreshes\n' +
          'and retries; a busy route backs off linearly.\n' +
          '\n' +
          'What to watch\n' +
          '-------------\n' +
          'If the retry loop ever masks a real routing failure, drop\n' +
          'the RouteBusy arm and let it surface.',
      },
    },
    memoryEntries: {
      'session.md': [
        { time: '00:27', text: "worker 'mobileui' blocked on: Should I use the existing socket?" },
        { time: '23:41', text: "spawned worker 'backchannel': Investigate a real bug from a live voice session…" },
        { time: '23:12', text: 'Alex prefers diffs read hunk-by-hunk, no line numbers aloud' },
        { time: '22:58', text: "worker 'tickets' asked: permission to delete outside the workspace: /tmp/vori90" },
        { time: '22:31', text: 'switched voice speed to 1.3× by voice instruction' },
      ],
      'continuity.md': [
        { time: 'Aug 20', text: 'The auth refactor is mid-flight; the token path landed, the retry wrapper is next.' },
        { time: 'Aug 20', text: "The 'tickets' sweep is parked on a permission question." },
        { time: 'Aug 20', text: 'Alex wants the browser UI verified against fixtures before the server lands.' },
      ],
    },
  };

  // A stand-in word clock: cue points at each word boundary, spread across
  // `duration` proportional to how much of the text that word accounts for.
  // Not a chars/sec estimate played back live — the real thing (mouth.py's
  // per-word Kokoro timings) — just a fixed schedule computed once so the
  // fixture demo exercises the same cues-shaped data the real app sends.
  function synthCues(text, duration) {
    const cues = [];
    const total = text.length || 1;
    let chars = 0;
    for (const word of text.split(/(\s+)/)) {
      chars += word.length;
      if (word.trim()) cues.push([duration * (chars / total), chars]);
    }
    return cues;
  }

  // ---- the fake feed ------------------------------------------------------
  function startFeed(api) {
    const st = JSON.parse(JSON.stringify(FIXTURES));
    const now = Date.now() / 1000;

    // Rebase the display-relative wall times so ages read like the design.
    st.attention.queue[0].queued_at = now - 15;
    st.attention.queue[1].queued_at = now - 70;
    st.attention.queue[2].queued_at = now - 60;
    st.attention.queue[2].expires_at = now + 41;
    const bc = st.agents.agents.backchannel;
    bc.spawned_at = now - 21 * 60; bc.updated_at = now - 2 * 60;
    const tk = st.agents.agents.tickets;
    tk.spawned_at = now - 11 * 60; tk.updated_at = now - 360;
    tk.blocked_since = now - 360;
    st.memory_meta.files[0].updated_at = now - 2 * 3600;
    st.memory_meta.files[1].updated_at = now - 20 * 3600;

    // The permission ask arrives live, 5 s in.
    const ask = st.permissions.pending;
    st.permissions = Object.assign({}, st.permissions, { pending: [] });

    // A running agent for the tail stream.
    st.agents.agents['auth-refactor'] = EXTRA.runningAgent(now);

    api.init(st);

    setTimeout(function () {
      ask.forEach(function (a) { a.asked_at = Date.now() / 1000; });
      const cur = api.get('permissions');
      api.patch('permissions',
        Object.assign({}, cur, { pending: cur.pending.concat(ask) }));
    }, 5000);

    // one tail line per second for the running agent
    let ti = 0;
    setInterval(function () {
      api.stream('tail', { label: 'auth-refactor',
                           line: EXTRA.tailLines[ti++ % EXTRA.tailLines.length] });
    }, 1000);

    // level events at 12 Hz cycling the four ambient states
    const phases = [
      ['idle', 2.5, 'listening'],
      ['hearing', 3.5, 'hearing'],
      ['thinking', 3.0, 'thinking'],
      ['speaking', 3.5, 'speaking'],
    ];
    let pi = 0, pt = 0, t = 0;
    const HZ = 12;
    setInterval(function () {
      t += 1 / HZ; pt += 1 / HZ;
      const ph = phases[pi];
      if (pt >= ph[1]) {
        pt = 0; pi = (pi + 1) % phases.length;
        const nx = phases[pi];
        const sess = api.get('session');
        if (sess && sess.activity !== 'muted') {
          api.patch('session', Object.assign({}, sess, { activity: nx[2] }));
        }
        if (nx[0] === 'speaking') {
          const c = api.get('conversation');
          if (c && c.speaking) {
            // A synthetic word clock — (seconds, chars-said-by-then) — so the
            // fixture crawl exercises the same cues-driven path the real
            // state layer feeds (state/48), not a fabricated chars/sec timer.
            api.patch('conversation', Object.assign({}, c,
              { speaking: Object.assign({}, c.speaking,
                { cues: synthCues(c.speaking.text || '', phases[pi][1]), spoken_chars: 0 }) }));
          }
        }
      }
      // Real synthetic amplitude curve for the speech phases; hard zero
      // elsewhere. Scaled to the RMS band a live capture actually measured
      // (0.0001-0.17, see app.js's levelToScale) rather than the 0..1 range
      // a plain linear meter wanted — the dB-mapped meter would otherwise
      // read the fixture as permanently loud.
      const raw = Math.max(0, Math.min(1,
        0.22 + 0.55 * Math.abs(Math.sin(t * 2.1)) * (0.6 + 0.4 * Math.sin(t * 0.7 + 1))
             + 0.08 * Math.sin(t * 13)));
      const amp = raw * 0.2;
      const cur = phases[pi][0];
      api.stream('level', {
        activity: cur === 'idle' ? 'listening' : cur,
        in: cur === 'hearing' ? amp : 0,
        out: cur === 'speaking' ? amp : 0,
        spoken: cur === 'speaking' ? pt : null,
        mic: Math.min(1, amp * 0.5),
      });
    }, 1000 / HZ);
  }

  window.VORI_FIXTURES = FIXTURES;
  window.VORI_FIXTURE_EXTRA = EXTRA;
  window.voriFixtureFeed = startFeed;
})();
