/** Prereqs.tsx's Continue control (bug fix: prereqs used to be a dead
 *  end — no control ever answered `onboarding_step` for it), its ON-16
 *  auto-refresh, the Install action (ON-7 addendum), and the "0 MB"
 *  download-size guard. */
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useSession } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { Prereqs } from './Prereqs';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

const BASE_SESSION = useSession.getState().data;

beforeEach(() => {
  mockAct.mockReset();
  useWiredStore.getState().setFromHello(
    { session: 1 },
    ['onboarding_recheck', 'onboarding_step', 'onboarding_install', 'cli_login'],
    [], undefined, [],
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  useSession.getState().apply(BASE_SESSION, -1);
});

/** One `clis[]` entry (macprereq) — a test only fills the fields the
 *  point of that test actually turns on; everything else gets a plain
 *  "installed, driveable, ready" default so an unrelated card never
 *  accidentally reads as the state under test. */
function cliCard(overrides: Partial<{
  id: string; label: string; driveable: boolean; installed: boolean;
  has_login: boolean; auth: string; version: string; reason: string;
  ready: boolean; installable: boolean;
}> & { id: string }) {
  return {
    label: overrides.id, driveable: true, installed: true, has_login: false,
    auth: 'unknown', version: '', reason: '', ready: true, installable: false,
    ...overrides,
  };
}

/** `optional` defaults the way the real rows do (`prereqs.py`): tmux
 *  alone is optional — git and the CLI can both hold Continue back. A
 *  test names it explicitly wherever the point is the flag itself.
 *
 *  `clis` is left off entirely (not just an empty array) unless a test
 *  passes it — an old backend's row has no `clis` key at all
 *  (frontend-must-tolerate-old-backend), and that is a different wire
 *  shape from a new backend sending `clis: []`, which never happens for
 *  the "cli" row in practice (`cli_discovery.CLIS` is never empty) but
 *  would still fall back to the old rendering the same way. */
function seedPrereqs(rows: Array<{
  id: string; ok: boolean; absent_here?: string;
  optional?: boolean; installable?: boolean;
  needs_sign_in?: boolean; sign_in_target?: string;
  clis?: ReturnType<typeof cliCard>[];
}>, install?: { id: string; state: string; error: string }) {
  useSession.getState().apply({
    ...BASE_SESSION,
    onboarding: {
      step: 'prereqs', steps: {}, clis: [], engine: '',
      agreement: { version: '', accepted_at: '' },
      prereqs: rows.map((r) => ({
        id: r.id, label: r.id, ok: r.ok, version: '', required_for: `${r.id} things`,
        blocks_text: false,
        // Deliberately different strings — a test that copies the wrong
        // one (the hint's prose, or required_for) must fail loudly rather
        // than pass by coincidence because they happened to match.
        hint: r.ok ? '' : `install ${r.id}`,
        command: r.ok ? '' : `run ${r.id}`,
        absent_here: r.absent_here ?? '',
        optional: r.optional ?? r.id === 'tmux',
        installable: r.installable ?? false,
        needs_sign_in: r.needs_sign_in ?? false,
        sign_in_target: r.sign_in_target ?? (r.needs_sign_in ? r.id : ''),
        ...(r.clis !== undefined ? { clis: r.clis } : {}),
      })),
      scan: { state: 'idle', groups: [], roots: [] },
      import: { state: 'idle', done: 0, total: 0, errors: [] },
      imports: [],
      install: install ?? { id: '', state: 'idle', error: '' },
    },
  } as never, 1);
}

/** session.py seeds `step: 'prereqs'` with an empty `prereqs` list before
 *  the actual check has run (§the first hello carries the step with an
 *  empty prereqs list) — this is that exact wire shape. */
function seedEmptyPrereqs() {
  useSession.getState().apply({
    ...BASE_SESSION,
    onboarding: {
      step: 'prereqs', steps: {}, prereqs: [], clis: [], engine: '',
      agreement: { version: '', accepted_at: '' },
      scan: { state: 'idle', groups: [], roots: [] },
      import: { state: 'idle', done: 0, total: 0, errors: [] },
      imports: [],
      install: { id: '', state: 'idle', error: '' },
    },
  } as never, 1);
}

describe('Prereqs', () => {
  test('an empty prereqs list (not checked yet) shows a neutral checking state, never an enabled Continue', () => {
    seedEmptyPrereqs();
    render(<Prereqs />);
    expect(screen.getByText(/checking this machine/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^continue$/i })).toBeDisabled();
  });

  test('an enabled Continue sends onboarding_step done when every row is ok', () => {
    seedPrereqs([{ id: 'git', ok: true }, { id: 'tmux', ok: true }]);
    render(<Prereqs />);
    const button = screen.getByRole('button', { name: /^continue$/i });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(mockAct).toHaveBeenCalledWith(
      'onboarding_step', { step: 'prereqs', state: 'done' }, expect.any(Function),
    );
  });

  test('Continue stays enabled and sends skipped when only an optional row is missing', () => {
    // tmux is optional (its absence only turns off the Shell section, never
    // memory) — so missing tmux alone must never hold Continue back.
    seedPrereqs([{ id: 'git', ok: true }, { id: 'tmux', ok: false }]);
    render(<Prereqs />);
    const button = screen.getByRole('button', { name: /^continue$/i });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(mockAct).toHaveBeenCalledWith(
      'onboarding_step', { step: 'prereqs', state: 'skipped' }, expect.any(Function),
    );
  });

  test('Continue is disabled with git missing, and names it', () => {
    seedPrereqs([{ id: 'git', ok: false }, { id: 'tmux', ok: true }]);
    render(<Prereqs />);
    const button = screen.getByRole('button', { name: /^continue$/i });
    expect(button).toBeDisabled();
    expect(screen.getByText(/install git to continue/i)).toBeInTheDocument();
    fireEvent.click(button);
    expect(mockAct).not.toHaveBeenCalledWith(
      'onboarding_step', expect.anything(), expect.any(Function),
    );
  });

  test('Continue is enabled once every required row is ok — red-prove by removing the disable', () => {
    // Same fixture as the disabled case above, git now ok: this is the
    // control that shows the previous test is actually exercising the
    // `disabled` wiring and not, say, a missing button entirely.
    seedPrereqs([{ id: 'git', ok: true }, { id: 'tmux', ok: true }]);
    render(<Prereqs />);
    expect(screen.getByRole('button', { name: /^continue$/i })).toBeEnabled();
    expect(screen.queryByText(/install git to continue/i)).not.toBeInTheDocument();
  });

  test('a row absent on this platform counts as settled, not missing, and reads in its own group', () => {
    seedPrereqs([{ id: 'git', ok: false, absent_here: 'not on this platform' }]);
    render(<Prereqs />);
    expect(screen.getByRole('heading', { name: /^not on this platform$/i })).toBeInTheDocument();
    expect(screen.getByText(/— not on this platform/i)).toBeInTheDocument();
    // It never sits among the rows that are actually this machine's to fix.
    expect(screen.queryByText(/needed for/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^continue$/i }));
    expect(mockAct).toHaveBeenCalledWith(
      'onboarding_step', { step: 'prereqs', state: 'done' }, expect.any(Function),
    );
  });

  test('an unwired backend shows a disabled Continue instead of a live one', () => {
    useWiredStore.getState().setFromHello({ session: 1 }, [], [], undefined, []);
    seedPrereqs([{ id: 'git', ok: true }]);
    render(<Prereqs />);
    expect(screen.getByRole('button', { name: /^continue$/i })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /^continue$/i }));
    expect(mockAct).not.toHaveBeenCalled();
  });

  describe('ON-16 auto-refresh', () => {
    beforeEach(() => vi.useFakeTimers());
    afterEach(() => vi.useRealTimers());

    test('polls onboarding_recheck on an interval while something is missing', () => {
      seedPrereqs([{ id: 'git', ok: false }]);
      render(<Prereqs />);
      mockAct.mockClear();
      act(() => vi.advanceTimersByTime(5000));
      expect(mockAct).toHaveBeenCalledWith('onboarding_recheck', {}, expect.any(Function));
    });

    test('stops polling once every row is settled', () => {
      seedPrereqs([{ id: 'git', ok: true }]);
      render(<Prereqs />);
      mockAct.mockClear();
      act(() => vi.advanceTimersByTime(20000));
      expect(mockAct).not.toHaveBeenCalled();
    });

    test('re-checks when the window regains focus', () => {
      seedPrereqs([{ id: 'git', ok: false }]);
      render(<Prereqs />);
      mockAct.mockClear();
      act(() => window.dispatchEvent(new Event('focus')));
      expect(mockAct).toHaveBeenCalledWith('onboarding_recheck', {}, expect.any(Function));
    });

    test('does not poll once nothing is wired to answer it', () => {
      useWiredStore.getState().setFromHello({ session: 1 }, [], [], undefined, []);
      seedPrereqs([{ id: 'git', ok: false }]);
      render(<Prereqs />);
      mockAct.mockClear();
      act(() => vi.advanceTimersByTime(20000));
      expect(mockAct).not.toHaveBeenCalled();
    });

    test('a tester sees a live "checked Ns ago" line beside Re-check, not silence', () => {
      seedPrereqs([{ id: 'git', ok: true }]);
      render(<Prereqs />);
      const initial = mockAct.mock.calls.find((c) => c[0] === 'onboarding_recheck');
      act(() => initial?.[2](true, ''));
      expect(screen.getByText(/checked just now/i)).toBeInTheDocument();
      act(() => vi.advanceTimersByTime(4000));
      expect(screen.getByText(/checked 4s ago/i)).toBeInTheDocument();
    });

    test('a Re-check press says manual; the poll never does', () => {
      seedPrereqs([{ id: 'git', ok: false }]);
      mockAct.mockImplementation((_act: string, _payload: unknown, cb?: (ok: boolean) => void) => cb?.(true));
      render(<Prereqs />);
      act(() => vi.advanceTimersByTime(5000));
      const polls = mockAct.mock.calls.filter((c) => c[0] === 'onboarding_recheck');
      expect(polls.length).toBeGreaterThan(0);
      expect(polls.every((c) => !(c[1] as { manual?: boolean }).manual)).toBe(true);
      mockAct.mockClear();
      fireEvent.click(screen.getByRole('button', { name: /^re-check$/i }));
      expect(mockAct).toHaveBeenCalledWith('onboarding_recheck', { manual: true }, expect.any(Function));
    });

    test('Re-check sits with the rows, not tucked beside Continue', () => {
      seedPrereqs([{ id: 'git', ok: false }]);
      // The mount-time check must answer, or the button stays "checking…".
      mockAct.mockImplementation((_act: string, _payload: unknown, cb?: (ok: boolean) => void) => cb?.(true));
      render(<Prereqs />);
      const recheckButton = screen.getByRole('button', { name: /^re-check$/i });
      const continueButton = screen.getByRole('button', { name: /^continue$/i });
      // Re-check's own control group precedes Continue's in the document —
      // it reads as attached to the rows above it, not the footer below.
      expect(recheckButton.compareDocumentPosition(continueButton))
        .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    });

    test('the Re-check button stays mounted through a check, never swapped for a different node', () => {
      seedPrereqs([{ id: 'git', ok: false }]);
      let resolveMountCheck: (() => void) | undefined;
      mockAct.mockImplementation((_act: string, _payload: unknown, cb?: (ok: boolean) => void) => {
        resolveMountCheck = () => cb?.(true);
      });
      render(<Prereqs />);

      // The mount-time check (ON-16) is still pending — the button must
      // already be the real node, disabled in place, not absent.
      const button = screen.getByRole('button', { name: /^re-check$/i });
      expect(button).toBeDisabled();

      act(() => resolveMountCheck?.());
      // Same element — a remount (a different node standing in while
      // `checking` was true) would fail this even though the role and name
      // still match.
      expect(screen.getByRole('button', { name: /^re-check$/i })).toBe(button);
      expect(button).toBeEnabled();

      // A second, user-clicked check: the button must stay exactly this
      // node throughout, just disabled again — never unmounted and
      // reinserted, which is what read as "disappears and reappears".
      fireEvent.click(button);
      expect(screen.getByRole('button', { name: /^re-check$/i })).toBe(button);
      expect(button).toBeDisabled();
    });
  });

  describe('status icons', () => {
    test('an ok row carries an accessible "installed" label', () => {
      seedPrereqs([{ id: 'git', ok: true }]);
      render(<Prereqs />);
      expect(screen.getByRole('img', { name: /^installed$/i })).toBeInTheDocument();
    });

    test('a missing row carries an accessible "missing" label, not "installed"', () => {
      seedPrereqs([{ id: 'git', ok: false }]);
      render(<Prereqs />);
      expect(screen.getByRole('img', { name: /^missing$/i })).toBeInTheDocument();
      expect(screen.queryByRole('img', { name: /^installed$/i })).not.toBeInTheDocument();
    });

    test('a row absent on this platform carries no status icon at all — it is not a status, it is a fact', () => {
      seedPrereqs([{ id: 'tmux', ok: false, absent_here: 'not on Windows' }]);
      render(<Prereqs />);
      expect(screen.queryByRole('img')).not.toBeInTheDocument();
    });
  });

  describe('the "Not on this platform" group', () => {
    test('a mix of a real missing row and an absent one never share the same list', () => {
      seedPrereqs([
        { id: 'git', ok: false },
        { id: 'tmux', ok: false, absent_here: 'not available on Windows in this release' },
      ]);
      render(<Prereqs />);
      // git — still this machine's to fix — keeps its full card, with the
      // "needed for" line the absent row never gets.
      expect(screen.getByText(/needed for git things/i)).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: /^not on this platform$/i })).toBeInTheDocument();
      expect(screen.getByText(/— not available on windows in this release/i)).toBeInTheDocument();
      // The disabled Continue only ever names the real gap.
      expect(screen.getByText(/^install git to continue$/i)).toBeInTheDocument();
    });
  });

  describe('CopyHintButton', () => {
    beforeEach(() => {
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: vi.fn().mockResolvedValue(undefined) },
        configurable: true,
      });
    });

    test('copies the row\'s bare command, never its hint, its required_for, or an install failure reason', async () => {
      seedPrereqs(
        [{ id: 'git', ok: false, installable: true }],
        // A failed install sits right beside the copy button in the same
        // row — the two must never be read from the same string.
        { id: 'git', state: 'error', error: 'winget failed: 0x8a15002b' },
      );
      render(<Prereqs />);
      fireEvent.click(screen.getByRole('button', { name: /copy the install command/i }));
      await act(async () => {});
      // `command` — a bare, runnable line — is what Copy must send to the
      // clipboard. The regression this guards: pasting the hint's prose
      // ("install git"), the required_for description ("git things"), or
      // the failure reason into a terminal is a syntax error, not an
      // install.
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith('run git');
      expect(navigator.clipboard.writeText).not.toHaveBeenCalledWith('install git');
      expect(navigator.clipboard.writeText).not.toHaveBeenCalledWith(
        expect.stringContaining('things'),
      );
      expect(navigator.clipboard.writeText).not.toHaveBeenCalledWith(
        expect.stringContaining('winget'),
      );
      expect(await screen.findByText(/^copied$/i)).toBeInTheDocument();
    });

    test('falls back to execCommand and says so when the async clipboard API refuses', async () => {
      (navigator.clipboard.writeText as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
        new Error('clipboard write not allowed'),
      );
      const execCommand = vi.fn().mockReturnValue(true);
      document.execCommand = execCommand;
      seedPrereqs([{ id: 'git', ok: false }]);
      render(<Prereqs />);
      fireEvent.click(screen.getByRole('button', { name: /copy the install command/i }));
      expect(await screen.findByText(/^copied$/i)).toBeInTheDocument();
      expect(execCommand).toHaveBeenCalledWith('copy');
    });

    test('says so plainly when neither copy path works, rather than staying silent', async () => {
      (navigator.clipboard.writeText as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
        new Error('clipboard write not allowed'),
      );
      document.execCommand = vi.fn().mockReturnValue(false);
      seedPrereqs([{ id: 'git', ok: false }]);
      render(<Prereqs />);
      fireEvent.click(screen.getByRole('button', { name: /copy the install command/i }));
      expect(await screen.findByText(/^copy failed$/i)).toBeInTheDocument();
    });
  });

  describe('Install (ON-7 addendum)', () => {
    test('an installable missing row offers an Install button that posts onboarding_install', () => {
      seedPrereqs([{ id: 'git', ok: false, installable: true }]);
      render(<Prereqs />);
      fireEvent.click(screen.getByRole('button', { name: /^install$/i }));
      expect(mockAct).toHaveBeenCalledWith(
        'onboarding_install', { id: 'git' }, expect.any(Function),
      );
    });

    test('a missing row with no automatic install offers no Install button', () => {
      seedPrereqs([{ id: 'git', ok: false, installable: false }]);
      render(<Prereqs />);
      expect(screen.queryByRole('button', { name: /^install$/i })).not.toBeInTheDocument();
    });

    test('a spinner and label show while this row\'s install is running', () => {
      seedPrereqs(
        [{ id: 'git', ok: false, installable: true }],
        { id: 'git', state: 'running', error: '' },
      );
      render(<Prereqs />);
      expect(screen.getByRole('img', { name: /^installing$/i })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /^installing…$/i })).toBeDisabled();
    });

    test('a plain failure reason shows after a failed install', () => {
      seedPrereqs(
        [{ id: 'git', ok: false, installable: true }],
        { id: 'git', state: 'error', error: 'winget is not recognized' },
      );
      render(<Prereqs />);
      expect(screen.getByRole('alert')).toHaveTextContent('winget is not recognized');
    });
  });

  describe('the CLI row is a card per CLI (macprereq, R finding A)', () => {
    test('pick-whichever copy and one card per CLI all render, in order', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'claude', label: 'Claude Code', installed: false, ready: false, installable: true }),
            cliCard({ id: 'codex', label: 'Codex CLI', installed: false, ready: false, installable: true }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByText(/pick whichever cli you want or already have/i)).toBeInTheDocument();
      expect(screen.getByText('Claude Code')).toBeInTheDocument();
      expect(screen.getByText('Codex CLI')).toBeInTheDocument();
    });

    test('a not-yet-installed, installable card offers its own Install button — sends the card\'s id, never the row\'s', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'claude', installed: false, ready: false, installable: true }),
          ],
        },
      ]);
      render(<Prereqs />);
      fireEvent.click(screen.getByRole('button', { name: /^install$/i }));
      expect(mockAct).toHaveBeenCalledWith(
        'onboarding_install', { id: 'claude' }, expect.any(Function),
      );
      expect(mockAct).not.toHaveBeenCalledWith(
        'onboarding_install', { id: 'cli' }, expect.any(Function),
      );
    });

    test('a not-yet-installed card with no automatic install offers no Install button', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'gemini', installed: false, ready: false, installable: false }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.queryByRole('button', { name: /^install$/i })).not.toBeInTheDocument();
    });

    test('installed but not confirmed signed in shows a pending icon and a Sign in button, never Install', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'claude', has_login: true, auth: 'unauthenticated', ready: false }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByRole('img', { name: /^needs sign-in$/i })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^install$/i })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /^sign in$/i }));
      expect(mockAct).toHaveBeenCalledWith(
        'cli_login', { platform: 'claude' }, expect.any(Function),
      );
    });

    test('a ready card reads ok with its version, no Install or Sign in button left over', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: true, clis: [
            cliCard({ id: 'claude', has_login: true, auth: 'authenticated', ready: true, version: '2.0.0' }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByText(/2\.0\.0/)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^sign in$/i })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^install$/i })).not.toBeInTheDocument();
      expect(screen.queryByRole('img', { name: /^needs sign-in$/i })).not.toBeInTheDocument();
    });

    test('a card with no adapter yet names its own reason, and offers neither Install nor Sign in', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'kiro', label: 'Kiro CLI', driveable: false, installed: false, ready: false, reason: 'no adapter for this CLI yet' }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByText('no adapter for this CLI yet')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^install$/i })).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^sign in$/i })).not.toBeInTheDocument();
    });

    test('a note from cli_login shows beside the card it answered, not a sibling card', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'claude', has_login: true, auth: 'unauthenticated', ready: false }),
            cliCard({ id: 'codex', has_login: true, auth: 'unauthenticated', ready: false }),
          ],
        },
      ]);
      mockAct.mockImplementation((actName: string, p: unknown, cb?: (ok: boolean, why?: string) => void) => {
        if (actName === 'cli_login' && (p as { platform: string }).platform === 'claude') {
          cb?.(false, 'could not open a sign-in window');
        }
      });
      render(<Prereqs />);
      const signInButtons = screen.getAllByRole('button', { name: /^sign in$/i });
      fireEvent.click(signInButtons[0]);
      expect(screen.getByText('could not open a sign-in window')).toBeInTheDocument();
      // Only one note on screen — it never doubled up beside the card that
      // was never clicked.
      expect(screen.getAllByText('could not open a sign-in window')).toHaveLength(1);
    });

    test('refusal side: Continue stays disabled while every card is missing or unsupported, naming the row', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: false, clis: [
            cliCard({ id: 'claude', installed: false, ready: false, installable: true }),
            cliCard({ id: 'kiro', driveable: false, installed: false, ready: false, reason: 'no adapter for this CLI yet' }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByRole('button', { name: /^continue$/i })).toBeDisabled();
      expect(screen.getByText(/^install cli to continue$/i)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /^continue$/i }));
      expect(mockAct).not.toHaveBeenCalledWith(
        'onboarding_step', expect.anything(), expect.any(Function),
      );
    });

    test('Continue is enabled the moment any one card is ready, even with another still missing', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        {
          id: 'cli', ok: true, clis: [
            cliCard({ id: 'claude', has_login: true, auth: 'authenticated', ready: true }),
            cliCard({ id: 'codex', installed: false, ready: false, installable: true }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByRole('button', { name: /^continue$/i })).toBeEnabled();
      expect(screen.queryByText(/to continue$/i)).not.toBeInTheDocument();
    });

    test('git missing and the CLI row both name themselves in one line', () => {
      seedPrereqs([
        { id: 'git', ok: false },
        {
          id: 'cli', ok: false, needs_sign_in: true, sign_in_target: 'claude', clis: [
            cliCard({ id: 'claude', has_login: true, auth: 'unauthenticated', ready: false }),
          ],
        },
      ]);
      render(<Prereqs />);
      expect(screen.getByText(/^install git and sign in to cli to continue$/i))
        .toBeInTheDocument();
    });
  });

  describe('an old backend with no `clis` field at all (frontend-must-tolerate-old-backend)', () => {
    test('installed but not signed in still shows a pending icon and a Sign in button, never Install', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        { id: 'cli', ok: false, needs_sign_in: true, sign_in_target: 'claude' },
      ]);
      render(<Prereqs />);
      expect(screen.getByRole('img', { name: /^needs sign-in$/i })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^install$/i })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /^sign in$/i }));
      expect(mockAct).toHaveBeenCalledWith(
        'cli_login', { platform: 'claude' }, expect.any(Function),
      );
    });

    test('signed in still reads ok, plainly, with no Sign in button left over', () => {
      seedPrereqs([{ id: 'git', ok: true }, { id: 'cli', ok: true }]);
      render(<Prereqs />);
      expect(screen.queryByRole('button', { name: /^sign in$/i })).not.toBeInTheDocument();
      expect(screen.queryByRole('img', { name: /^needs sign-in$/i })).not.toBeInTheDocument();
    });

    test('Continue is still disabled while the CLI needs sign-in, even with git ok', () => {
      seedPrereqs([
        { id: 'git', ok: true },
        { id: 'cli', ok: false, needs_sign_in: true, sign_in_target: 'claude' },
      ]);
      render(<Prereqs />);
      expect(screen.getByRole('button', { name: /^continue$/i })).toBeDisabled();
      expect(screen.getByText(/^sign in to cli to continue$/i)).toBeInTheDocument();
    });
  });

  describe('the speech-model download line', () => {
    function seedWeights(weights: { stage: string; total_bytes: number }) {
      seedPrereqs([{ id: 'git', ok: true }]);
      useSession.getState().apply({ ...useSession.getState().data, weights: {
        stage: weights.stage, file: '', done: 0, total: 0, eta_s: 0,
        total_bytes: weights.total_bytes, error: '',
      } } as never, 1);
    }

    test('never renders "about 0 MB" — the line is omitted when the size is unknown', () => {
      seedWeights({ stage: 'idle', total_bytes: 0 });
      render(<Prereqs />);
      expect(screen.queryByText(/will download about/i)).not.toBeInTheDocument();
    });

    test('renders the real size once one is known', () => {
      seedWeights({ stage: 'idle', total_bytes: 500_000_000 });
      render(<Prereqs />);
      expect(screen.getByText(/will download about 500 MB/i)).toBeInTheDocument();
    });
  });
});
