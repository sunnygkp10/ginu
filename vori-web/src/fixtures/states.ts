/**
 * The fixture payloads. Shapes follow `vori/state/fixtures.py` — the
 * backend's own worked examples — trimmed to what each state needs.
 */

import type { FixtureName } from './index';
import type { ConnState } from '../store/live';
import { useLive } from '../store/live';
import {
  attentionWaiting, homeVoice, memoryVault, phoneRemote, remoteOpen, remotePhone, settingsEngine,
  SPEAKING_TEXT, tasksDone, tasksNewCard, tasksRunning,
} from './film';

interface Fixture {
  slices: Record<string, unknown>;
  acts?: string[];
  conn?: ConnState;
  /** answers for server queries, for screens that read detail through
   *  `useServerQuery` rather than a slice (Memory) */
  queries?: Record<string, (params: Record<string, unknown>) => unknown>;
  /** open the attention panel once installed */
  openAttention?: boolean;
}

const baseSession = {
  mode: 'normal', mic_attention: 'voice', incognito: false,
  activity: 'listening', activity_detail: '', transport: 'local',
  remote: { state: 'off', capability: '', remaining_s: 0 },
  started_at: Date.now() / 1000 - 8061, duration_s: 8061,
  model: 'claude-opus-5', permission_mode: 'bypassPermissions',
  cpu_pct: 0, mem_pct: 0, speaker_muted: false, mic_muted: false,
};

const baseConversation = {
  lines: [
    { kind: 'you', text: 'how far along is the auth refactor?' },
    { kind: 'claude', text: 'The worker finished the token path — two files changed, tests green.' },
    { kind: 'event', text: "worker 'auth-refactor' finished" },
  ],
  pending: [], speaking: {}, partial: '',
  turn_active: false, turn_tools: [], turn_count: 41,
};

const ALL_ACTS = ['say', 'mic_mute', 'speaker_mute', 'approve', 'deny', 'always', 'permission_dismiss', 'permission_reopen', 'navigate_report'];

/** The onboarding slice's own defaults (SessionSlice.onboarding, schema
 *  §1.4) — each onboarding fixture below only overrides what its state
 *  actually differs on. */
const baseOnboarding = {
  step: 'gate', steps: {}, prereqs: [] as unknown[], clis: [] as unknown[], engine: '',
  agreement: { version: '', accepted_at: '' },
  scan: { state: 'idle', groups: [] as unknown[], roots: [] as string[] },
  import: { state: 'idle', done: 0, total: 0, errors: [] as unknown[] },
};

export function fixtureState(name: FixtureName): Fixture {
  switch (name) {
    case 'voice-idle':
      return {
        slices: {
          session: { ...baseSession, activity: 'listening' },
          conversation: baseConversation,
        },
        acts: ALL_ACTS,
      };
    case 'voice-listening':
      return {
        slices: {
          session: { ...baseSession, activity: 'hearing' },
          conversation: { ...baseConversation, partial: 'so what I want is' },
        },
        acts: ALL_ACTS,
      };
    case 'voice-thinking':
      return {
        slices: {
          session: { ...baseSession, activity: 'thinking', activity_detail: 'Edit 3.2s' },
          conversation: {
            ...baseConversation,
            turn_active: true,
            turn_tools: ['reading session.py', 'searching for CFG'],
          },
        },
        acts: ALL_ACTS,
      };
    case 'voice-speaking':
      return {
        slices: {
          session: { ...baseSession, activity: 'speaking' },
          conversation: {
            ...baseConversation,
            speaking: { text: 'The worker finished the token path.', spoken_chars: 21 },
            pending: ['The retry wrapper is next.'],
          },
        },
        acts: ALL_ACTS,
      };
    // The launch film's captures.
    // One fictional project runs through all of them — film.ts holds the data.
    case 'film-tasks-running':
      return tasksRunning();
    case 'film-tasks-done':
      return tasksDone();
    case 'film-attention':
      return attentionWaiting();
    case 'film-tasks-new-card':
      return tasksNewCard();
    case 'film-home-thinking':
      return homeVoice('thinking');
    case 'film-home-speaking':
      return homeVoice('speaking');
    case 'film-home-listening':
      return homeVoice('listening');
    case 'film-home-speaking-again':
      return homeVoice('speaking-again');
    case 'film-memory':
      return memoryVault();
    case 'film-settings-engine':
      return settingsEngine();
    case 'film-phone-remote':
      return phoneRemote();
    case 'film-remote-open':
      return remoteOpen();
    case 'film-remote-scanner':
    case 'film-remote-passcode':
      return remotePhone();
    case 'agent_crashed':
      return {
        slices: {
          session: baseSession,
          agents: {
            agents: {
              'auth-refactor': {
                label: 'auth-refactor', status: 'failed', role: 'specialist',
                model: 'sonnet', task: 'Refactor the token path.',
                result: '', summary: '',
                harvest_note: 'process exited 137 before a handover was written',
                tail: ['⟩ Bash  pytest tests/test_token.py', 'Killed: 9'],
                session_id: '', pid: 0, base_branch: 'main', base_commit: 'abc1234',
                branch: '', head_commit: '', dirty_files: 2, commits: 0,
                transcript_path: '', worktree_path: '~/.vori/worktrees/auth-refactor',
                spawned_at: 0, updated_at: 0, blocked_since: 0, question: '',
                dependents: 0, irreversible_pending: false, tool_uses: 17,
                narrate: false, schema_version: 1,
              },
            },
            scratchpad: {},
          },
        },
        acts: [...ALL_ACTS, 'agent_send', 'archived_list'],
      };
    case 'whisper_load_failed':
      return {
        slices: {
          session: {
            ...baseSession, activity: 'muted', mic_muted: true,
            activity_detail: 'whisper failed to load: Metal out of memory',
          },
          machine: {
            input_device: 'MacBook Pro Microphone', output_device: 'MacBook Pro Speakers',
            device_pair: 'builtin', coupled: true,
            audio_health: { watchdog: 'failed', aec: 'whisper load failed' },
            wakelock_reasons: [],
          },
        },
        acts: ALL_ACTS,
      };
    case 'audio-choice-fallback':
      return {
        slices: {
          session: baseSession,
          machine: {
            input_device: 'MacBook Pro Microphone', output_device: 'MacBook Pro Speakers',
            device_pair: 'builtin', coupled: true, wakelock_reasons: [],
            audio_choice: {
              supported: true, why: '',
              inputs: [
                { id: 'mic', name: 'MacBook Pro Microphone', transport: 'built-in', is_default: true, available: true },
              ],
              outputs: [
                { id: 'spk', name: 'MacBook Pro Speakers', transport: 'built-in', is_default: true, available: true },
                { id: 'bt:out', name: "Alex's AirPods Pro", transport: 'bluetooth', is_default: false, available: false },
              ],
              selected: { input: null, output: 'bt:out' },
              in_use: { input: 'mic', output: 'spk' },
              fallback: { output: "Alex's AirPods Pro was disconnected — using the system default (MacBook Pro Speakers)" },
              switching: false, blocked: null, audio_home: 'local',
            },
          },
        },
        acts: ALL_ACTS,
      };
    case 'model_downloading':
      return {
        slices: {
          session: {
            ...baseSession, activity: 'thinking',
            activity_detail: 'downloading whisper large-v3-turbo — 41%',
          },
        },
        acts: [],
      };
    case 'server_unreachable':
      return { slices: {}, acts: [], conn: 'unreachable' };
    case 'remote-waiting':
      // The slice itself stays 'off' here — a WAITING pairing window is
      // signalled only by the live `pairing` stream (see occupant.ts and
      // Connections.tsx), never the session slice. `installFixtures` sets
      // that stream once this fixture applies.
      return {
        slices: { session: { ...baseSession, transport: 'local' } },
        acts: ['session_command'],
      };
    case 'remote-connected':
      return {
        slices: {
          session: {
            ...baseSession, transport: 'remote',
            remote: { state: 'connected', capability: 'display', remaining_s: 5400 },
          },
        },
        acts: ['session_command'],
      };
    case 'remote-degraded':
      // relay design §5.5: the relay's own health, independent of whether
      // a phone happens to be attached — this fixture shows it un-attached
      // (WAITING-shaped) since that is the more common real case.
      return {
        slices: {
          session: {
            ...baseSession, transport: 'local',
            remote: {
              state: 'waiting', capability: '', remaining_s: 5400,
              relay_health: { state: 'degraded', reason: 'disk: 210MB free (< 500MB)' },
            },
          },
        },
        acts: ['session_command'],
      };
    case 'remote-burned':
      // docs/bugs.md #3: five wrong passcodes ended the window server-side.
      return {
        slices: {
          session: {
            ...baseSession, transport: 'local',
            remote: { state: 'burned', capability: '', remaining_s: 0 },
          },
        },
        acts: ['session_command'],
      };
    // onboarding design §12.1: a healthy live server never shows a first
    // run again once one has completed, so these three states — the gate,
    // a missing prerequisite, and the import step — need fixtures.
    case 'onboarding-gate':
      return {
        slices: {
          session: { ...baseSession, landing: true, onboarding: baseOnboarding },
        },
        acts: ['onboarding_accept', 'onboarding_decline'],
      };
    case 'onboarding-prereqs-missing':
      return {
        slices: {
          session: {
            ...baseSession, landing: true,
            onboarding: {
              ...baseOnboarding, step: 'prereqs',
              prereqs: [
                {
                  id: 'git', label: 'git', ok: false, version: '',
                  required_for: 'memory, projects, extensions and the Work section',
                  blocks_text: false,
                  hint: "Ginu needs git 2.30 or newer. Install Apple's command line tools with `xcode-select --install`, or a current git with `brew install git`.",
                  absent_here: '', optional: false, installable: false,
                  needs_sign_in: false, sign_in_target: '',
                },
                {
                  id: 'tmux', label: 'tmux', ok: true, version: '3.4',
                  required_for: 'the Shell section and the in-app CLI sign-in',
                  blocks_text: false, hint: '', absent_here: '',
                  optional: true, installable: false,
                  needs_sign_in: false, sign_in_target: '',
                },
                {
                  id: 'cli', label: 'Supported CLI', ok: false, version: '',
                  required_for: 'talking to Ginu at all', blocks_text: false,
                  hint: '', absent_here: '', optional: false, installable: false,
                  needs_sign_in: true, sign_in_target: 'claude',
                  clis: [
                    {
                      id: 'claude', label: 'Claude Code', driveable: true,
                      installed: true, has_login: true, auth: 'unauthenticated',
                      version: '2.0.0', reason: '', ready: false, installable: false,
                    },
                    {
                      id: 'codex', label: 'Codex CLI', driveable: true,
                      installed: false, has_login: true, auth: 'unavailable',
                      version: '', reason: '', ready: false, installable: true,
                    },
                    {
                      id: 'kiro', label: 'Kiro CLI', driveable: false,
                      installed: false, has_login: false, auth: 'unavailable',
                      version: '', reason: 'no adapter for this CLI yet',
                      ready: false, installable: false,
                    },
                    {
                      id: 'gemini', label: 'Gemini CLI', driveable: true,
                      installed: false, has_login: false, auth: 'unavailable',
                      version: '', reason: '', ready: false, installable: true,
                    },
                  ],
                },
              ],
              install: { id: '', state: 'idle', error: '' },
            },
            vault: { status: 'unavailable', error: 'git ≥ 2.30 is not installed' },
            weights: { stage: 'idle', file: '', done: 0, total: 0, eta_s: 0, total_bytes: 2_300_000_000, error: '' },
          },
        },
        acts: ['onboarding_recheck'],
      };
    case 'onboarding-import':
      return {
        slices: {
          session: {
            ...baseSession, landing: true,
            onboarding: {
              ...baseOnboarding, step: 'import',
              // task 3.11 wired the real acts; this is a finished scan
              // with one of every status the screen draws differently —
              // new, blocked, and already-imported — a live server past
              // its first run can't show any of this on demand.
              scan: {
                state: 'done',
                roots: ['/Users/alex/code/ginu'],
                groups: [
                  {
                    key: 'claude:user:', cli: 'claude', scope: 'user',
                    label: 'claude — your own files', count: 2,
                    items: [
                      {
                        id: 'fx-claude-md', cli: 'claude', scope: 'user', kind: 'instructions',
                        path: '/Users/alex/.claude/CLAUDE.md', rel: 'CLAUDE.md', title: 'CLAUDE.md',
                        bytes: 2400, sha256: 'fx1', project_hint: '', status: 'new',
                        blocked_reason: '', destination: 'memory/conventions/claude-instructions-claude-md.md',
                      },
                      {
                        id: 'fx-leak-md', cli: 'claude', scope: 'user', kind: 'rules',
                        path: '/Users/alex/.claude/rules/leak.md', rel: 'rules/leak.md', title: 'leak.md',
                        bytes: 900, sha256: 'fx2', project_hint: '', status: 'blocked',
                        blocked_reason: 'looks like it contains a key', destination: 'memory/conventions/leak.md',
                      },
                    ],
                  },
                  {
                    key: 'codex:user:', cli: 'codex', scope: 'user',
                    label: 'codex — your own files', count: 1,
                    items: [
                      {
                        id: 'fx-agents-md', cli: 'codex', scope: 'user', kind: 'instructions',
                        path: '/Users/alex/.codex/AGENTS.md', rel: 'AGENTS.md', title: 'AGENTS.md',
                        bytes: 640, sha256: 'fx3', project_hint: '', status: 'imported',
                        blocked_reason: '', destination: 'memory/conventions/codex-instructions-agents-md.md',
                      },
                    ],
                  },
                ],
              },
            },
          },
        },
        acts: ['onboarding_scan', 'onboarding_import'],
      };
  }
}

/** Drive the level feed so the face moves the way the live server moves it. */
export function voiceFixture(name: FixtureName): void {
  if (name.startsWith('film-')) return filmVoiceFixture(name);
  let phase = 0;
  setInterval(() => {
    phase += 0.083;
    const wob = Math.abs(Math.sin(phase * 7));
    const level =
      name === 'voice-listening' ? { activity: 'hearing', in: 0.12 + 0.1 * wob, out: 0 }
      : name === 'voice-speaking' ? { activity: 'speaking', in: 0, out: 0.1 + 0.06 * wob }
      : name === 'voice-thinking' ? { activity: 'thinking', in: 0, out: 0 }
      : { activity: 'listening', in: 0, out: 0 };
    useLive.getState().setLevel({ detail: '', spoken: 0, ...level });
  }, 83);
}

/** The film's Home frames: same face wobble as the voice fixtures, and for a
 *  speaking line a real clock — `spoken` counts up from zero at wall speed
 *  and holds at the end of the line, so the lit words follow the cue times
 *  the way they do live. */
function filmVoiceFixture(name: FixtureName): void {
  const activity = name.includes('listening') ? 'hearing'
    : name.includes('speaking') ? 'speaking'
    : name.includes('thinking') ? 'thinking' : 'listening';
  const text = name === 'film-home-speaking' ? SPEAKING_TEXT.speaking
    : SPEAKING_TEXT['speaking-again'];
  const lineSeconds = text.split(/\s+/).length * 0.34;
  const t0 = performance.now();
  let phase = 0;
  setInterval(() => {
    phase += 0.083;
    const wob = Math.abs(Math.sin(phase * 7));
    const level = activity === 'hearing' ? { activity, in: 0.12 + 0.1 * wob, out: 0 }
      : activity === 'speaking' ? { activity, in: 0, out: 0.1 + 0.06 * wob }
      : { activity, in: 0, out: 0 };
    const spoken = Math.min(lineSeconds, (performance.now() - t0) / 1000);
    useLive.getState().setLevel({ detail: '', spoken, ...level });
  }, 83);
}
