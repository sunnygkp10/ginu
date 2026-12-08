import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { ACCOUNT_STATUS } from '../account/account';
import { queryClient } from '../connection/query';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import {
  FeedbackBugRailButton, FeedbackModule, FeedbackSettingsRow, useFeedbackShell,
} from './FeedbackModule';
import { HelpMenu } from '../help/HelpMenu';
import { MemoryRouter } from 'react-router-dom';

const state = vi.hoisted(() => ({ desktop: true }));
const send = vi.hoisted(() => vi.fn());
const query = vi.hoisted(() => vi.fn());
vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => state.desktop }));
// `query` is here because the sheet reads the account row's own hook for
// §6.1's notice — the two surfaces must not be able to disagree about
// whether somebody is signed in.
vi.mock('../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => send(...args),
    query: (...args: unknown[]) => query(...args),
  },
}));

function mount(control: 'top' | 'settings' | 'bug' = 'top') {
  const Control = control === 'top' ? HelpMenu : control === 'settings' ? FeedbackSettingsRow : FeedbackBugRailButton;
  return render(<MemoryRouter><Control /><FeedbackModule /></MemoryRouter>);
}

function open(control: 'top' | 'settings' | 'bug' = 'top') {
  mount(control);
  if (control === 'top') {
    fireEvent.click(screen.getByRole('button', { name: 'help and feedback' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Feedback' }));
    return;
  }
  fireEvent.click(screen.getByRole('button', { name: control === 'bug' ? 'Report a bug' : /feedback/i }));
}

function ack(call: number, ok: boolean, why = '', data: unknown = {}) {
  act(() => send.mock.calls[call][2](ok, why, data));
}

beforeEach(() => {
  send.mockReset();
  query.mockReset();
  state.desktop = true;
  useFeedbackShell.setState({ open: false });
  useWiredStore.setState({
    ready: true,
    acts: new Set(['feedback_excerpt', 'feedback_submit']),
    // cleared, so a test that reads the account cannot leak into the next one
    queries: undefined,
  });
});

describe('feedback capability and sheet', () => {
  test.each([null, new Set<string>(), new Set(['feedback_excerpt'])])(
    'an older or partially wired backend is not offered the control',
    (acts) => {
      useWiredStore.setState({ acts });
      mount();
      fireEvent.click(screen.getByRole('button', { name: 'help and feedback' }));
      expect(screen.getByRole('menuitem', { name: 'Help' })).toBeTruthy();
      expect(screen.queryByRole('menuitem', { name: 'Feedback' })).toBeNull();
      expect(screen.queryByRole('dialog')).toBeNull();
    },
  );

  test.each([null, new Set<string>(), new Set(['feedback_excerpt'])])(
    'an older or partially wired backend is not offered the rail bug door either',
    (acts) => {
      useWiredStore.setState({ acts });
      mount('bug');
      expect(screen.queryByRole('button', { name: 'Report a bug' })).toBeNull();
      expect(screen.queryByRole('dialog')).toBeNull();
    },
  );

  test('the desktop control opens a token-driven centred modal with all three types', () => {
    open();
    expect(screen.getByRole('dialog')).toHaveClass('vori-modal-dialog-motion');
    expect(screen.getByRole('dialog', { name: 'Feedback' })).toBeVisible();
    expect(screen.getByRole('radiogroup', { name: 'Feedback type' })).toBeVisible();
    expect(screen.getAllByRole('radio')).toHaveLength(3);
    expect(screen.getByRole('button', { name: 'about Report a bug or ask for something' })).toBeVisible();
    expect(screen.getByText('You are not signed in. Without an email above we cannot write to you; your reference will be on screen.')).toBeVisible();
  });

  test('the rail bug icon opens the same modal straight into the bug form, chooser skipped', () => {
    open('bug');
    expect(screen.getByRole('dialog', { name: 'Report a bug' })).toBeVisible();
    expect(screen.queryByRole('radiogroup', { name: 'Feedback type' })).toBeNull();
    expect(screen.queryByRole('radio')).toBeNull();
    expect(screen.getByLabelText('Description')).toBeVisible();
    expect(screen.getByRole('checkbox', { name: /Include the last 30 minutes/ })).toBeVisible();
  });

  test('a report opened from the rail bug icon submits as a bug without ever touching the chooser', () => {
    open('bug');
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Mic dropped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It just stopped.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    expect(send).toHaveBeenCalledWith('feedback_submit', {
      kind: 'bug', title: 'Mic dropped', text: 'It just stopped.', include_log: false,
    }, expect.any(Function));
  });

  test('feature requests carry title and text only', () => {
    open();
    fireEvent.click(screen.getByRole('radio', { name: 'Feature request' }));
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Keyboard navigation' } });
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: 'Let me move without a pointer.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    expect(send).toHaveBeenCalledWith('feedback_submit', {
      kind: 'feature',
      title: 'Keyboard navigation',
      text: 'Let me move without a pointer.',
    }, expect.any(Function));
  });
});

/** §6.1's notice, in all three states. The signed-out one is asserted above,
 *  in the sheet test, where the account is not served at all — which is the
 *  same reading, because nothing in such a build can have written a session. */
describe('§6.1 pre-submit notice', () => {
  const signedIn = (doors: unknown[]) => {
    queryClient.clear();
    useLive.getState().setConn('live');
    useWiredStore.setState({ queries: new Set([ACCOUNT_STATUS]) });
    query.mockResolvedValue({ signed_in: true, reachable: true, doors });
  };

  test('signed in, an address held: Ginu will email you about this', async () => {
    signedIn([{ door: 'google', email: 'user@example.com' }]);
    open();
    expect(await screen.findByText(
      'You are signed in, so Ginu will email you about this. Your reference is on screen too.',
    )).toBeVisible();
  });

  test('§2.5 ID-4: signed in, no door gave an address — said before submitting, not after', async () => {
    signedIn([{ door: 'github', email: null }]);
    open();
    const notice = await screen.findByText(
      'You will not get an email about this — GitHub did not give Ginu a confirmed email address. Your reference will be on screen; write it down.',
    );
    expect(notice).toBeVisible();
    // §2.5's sentence verbatim, and a door other than GitHub is named as
    // itself: an account signed in through Apple alone must not be sent to
    // fix a GitHub setting.
    expect(notice).toHaveTextContent('GitHub did not give Ginu a confirmed email address');
  });

  test('an account signed in through a non-GitHub door names that door instead', async () => {
    signedIn([{ door: 'apple', email: null }]);
    open();
    expect(await screen.findByText(
      'You will not get an email about this — Apple did not give Ginu a confirmed email address. Your reference will be on screen; write it down.',
    )).toBeVisible();
  });
});

describe('bug-report excerpt boundary', () => {
  test('the browser displays Python lines and edits by one-based line number', () => {
    open();
    fireEvent.click(screen.getByRole('checkbox', { name: /Include the last 30 minutes/ }));
    expect(send).toHaveBeenLastCalledWith('feedback_excerpt', { action: 'build' }, expect.any(Function));
    ack(0, true, '', {
      lines: ['first scrubbed line', 'second <email>'], disabled: false, reason: '', confirmed: false,
    });
    expect(screen.getByRole('list', { name: 'Log excerpt preview' })).toHaveTextContent('second <email>');
    fireEvent.click(screen.getByRole('button', { name: 'Remove log line 2' }));
    expect(send).toHaveBeenLastCalledWith('feedback_excerpt', { action: 'remove', line: 2 }, expect.any(Function));
    ack(1, true, '', {
      lines: ['first scrubbed line'], disabled: false, reason: '', confirmed: false,
    });
    expect(screen.queryByText('second <email>')).toBeNull();
  });

  test('a bug cannot submit before Python confirms, and never returns preview bytes in submit', () => {
    open();
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Audio stopped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It went quiet.' } });
    fireEvent.click(screen.getByRole('checkbox', { name: /Include the last 30 minutes/ }));
    ack(0, true, '', { lines: ['scrubbed'], disabled: false, reason: '', confirmed: false });
    expect(screen.getByRole('button', { name: 'Submit' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm log excerpt' }));
    expect(send).toHaveBeenLastCalledWith('feedback_excerpt', { action: 'confirm' }, expect.any(Function));
    ack(1, true, '', { lines: ['scrubbed'], disabled: false, reason: '', confirmed: true });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    expect(send).toHaveBeenLastCalledWith('feedback_submit', {
      kind: 'bug', title: 'Audio stopped', text: 'It went quiet.', include_log: true,
    }, expect.any(Function));
    expect(send.mock.calls[2][1]).not.toHaveProperty('lines');
    expect(send.mock.calls[2][1]).not.toHaveProperty('digest');
  });

  test('the phone settings door disables logs with the specified reason', () => {
    state.desktop = false;
    open('settings');
    expect(screen.getByRole('checkbox', { name: /Include the last 30 minutes/ })).toBeDisabled();
    expect(screen.getByText('The log lives on your computer. Attach it from there.')).toBeVisible();
    fireEvent.click(screen.getByRole('checkbox', { name: /Include the last 30 minutes/ }));
    expect(send).not.toHaveBeenCalled();
  });

  test('the cap refusal offers Python’s narrowing action', () => {
    open();
    fireEvent.click(screen.getByRole('checkbox', { name: /Include the last 30 minutes/ }));
    ack(0, true, '', { lines: ['large'], disabled: false, reason: '', confirmed: false });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm log excerpt' }));
    ack(1, false, 'This excerpt is 2,314 lines and 340 KB. The limit is 200 KB.', {
      lines: ['large'], disabled: false, reason: '', confirmed: false, too_large: true,
    });
    expect(screen.getByRole('alert')).toHaveTextContent('The limit is 200 KB');
    fireEvent.click(screen.getByRole('button', { name: 'Use the last 10 minutes instead' }));
    expect(send).toHaveBeenLastCalledWith('feedback_excerpt', { action: 'narrow' }, expect.any(Function));
  });
});

/** Windows report-sheet diagnosis: an act with no reply (a socket that
 *  dropped mid-flight, or anything else that swallows the ack) must never
 *  leave the sheet stuck on "Queuing…" forever — it was found stuck exactly
 *  that way on a Windows build. */
describe('an act that never comes back', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  test('submit times out into a visible error, and the draft is not lost', () => {
    open('bug');
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Mic dropped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It just stopped.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    expect(screen.getByRole('button', { name: 'Submit' })).toHaveAttribute('aria-busy', 'true');

    act(() => { vi.advanceTimersByTime(10_000); });

    expect(screen.getByRole('alert')).toHaveTextContent('did not respond in time');
    expect(screen.getByRole('button', { name: 'Submit' })).toBeVisible();
    expect(screen.getByLabelText('Title')).toHaveValue('Mic dropped');
    // a late real ack after the timeout already fired must not resurrect it
    ack(0, true, '', { reference: 'P-LATE-0000' });
    expect(screen.queryByText('Queued for delivery')).toBeNull();
  });

  test('an ok ack with no reference still shows the queued state, not a silently re-enabled form', () => {
    open('bug');
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Mic dropped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It just stopped.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    ack(0, true, '', {});
    expect(screen.getByText('Queued for delivery')).toBeVisible();
    expect(screen.queryByText(/^Reference /)).toBeNull();
  });

  test('a real ack arriving before the timeout wins, and the timer never fires late', () => {
    open('bug');
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Mic dropped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It just stopped.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    ack(0, true, '', { reference: 'P-ONTIME-0000' });
    expect(screen.getByText('Queued for delivery')).toBeVisible();

    act(() => { vi.advanceTimersByTime(10_000); });
    expect(screen.getByText('Queued for delivery')).toBeVisible();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('filing a second report', () => {
  function fill(titleLabel: string, textLabel: string) {
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: titleLabel } });
    fireEvent.change(screen.getByLabelText(textLabel), { target: { value: 'Detail.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
  }

  test.each([
    ['Bug', 'Description', 'bug'],
    ['Feature request', 'Text', 'feature'],
    ['Feedback', 'Text', 'feedback'],
  ])('after a %s is queued, "Send another" returns a blank form that submits', (label, textLabel, kind) => {
    open();
    fireEvent.click(screen.getByRole('radio', { name: label }));
    fill('First', textLabel);
    ack(0, true, '', { reference: 'P-AAAA-BBBB' });
    expect(screen.getByText('Reference P-AAAA-BBBB')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'Send another' }));
    expect(screen.getByLabelText('Title')).toHaveValue('');
    expect(screen.getByRole('radio', { name: label })).toHaveAttribute('aria-checked', 'true');
    fill('Second', textLabel);
    expect(send).toHaveBeenLastCalledWith('feedback_submit', expect.objectContaining({ kind, title: 'Second' }), expect.any(Function));
  });

  test('reopening the dialog after a report starts fresh, not on the old receipt', () => {
    open('bug');
    fill('First', 'Description');
    ack(0, true, '', { reference: 'P-AAAA-BBBB' });
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(useFeedbackShell.getState().open).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Report a bug' }));
    expect(screen.queryByText(/Reference P-AAAA-BBBB/)).toBeNull();
    expect(screen.getByLabelText('Title')).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Submit' })).toBeDisabled();
  });

  test('an abandoned draft is also cleared on reopen', () => {
    open();
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Half written' } });
    fireEvent.click(screen.getByRole('button', { name: 'Close feedback' }));
    expect(useFeedbackShell.getState().open).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'help and feedback' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Feedback' }));
    expect(screen.getByLabelText('Title')).toHaveValue('');
  });
});

describe('the receipt follows delivery', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    useWiredStore.setState({ acts: new Set(['feedback_excerpt', 'feedback_submit', 'feedback_status']) });
  });
  afterEach(() => { vi.useRealTimers(); });

  function submitted() {
    open('bug');
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Mic dropped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It just stopped.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    ack(0, true, '', { reference: 'P-AAAA-BBBB' });
  }
  const statusCalls = () => send.mock.calls.filter((c) => c[0] === 'feedback_status');

  test('Queued becomes Sent once the outbox reports delivery, and polling stops', () => {
    submitted();
    expect(screen.getByText('Queued for delivery')).toBeVisible();
    act(() => { vi.advanceTimersByTime(2_000); });
    expect(statusCalls()).toHaveLength(1);
    expect(statusCalls()[0][1]).toEqual({ reference: 'P-AAAA-BBBB' });
    act(() => statusCalls()[0][2](true, 'sent', { reference: 'P-AAAA-BBBB', status: 'sent' }));
    expect(screen.getByText('Sent')).toBeVisible();
    expect(screen.queryByText('Queued for delivery')).toBeNull();
    expect(screen.getByText('Reference P-AAAA-BBBB')).toBeVisible();
    act(() => { vi.advanceTimersByTime(10_000); });
    expect(statusCalls()).toHaveLength(1);
  });

  test('a report still queued stays visibly queued and keeps being checked', () => {
    submitted();
    for (let i = 0; i < 3; i += 1) {
      act(() => { vi.advanceTimersByTime(2_000); });
      act(() => statusCalls()[i][2](true, 'queued', { status: 'queued' }));
    }
    expect(statusCalls()).toHaveLength(3);
    expect(screen.getByText('Queued for delivery')).toBeVisible();
    expect(screen.queryByText('Sent')).toBeNull();
  });

  test('a backend without feedback_status keeps the old queued receipt and never polls', () => {
    useWiredStore.setState({ acts: new Set(['feedback_excerpt', 'feedback_submit']) });
    submitted();
    act(() => { vi.advanceTimersByTime(10_000); });
    expect(statusCalls()).toHaveLength(0);
    expect(screen.getByText('Queued for delivery')).toBeVisible();
  });
});

describe('optional contact email for signed-out reporters', () => {
  // the §6.1 tests above leave a signed-in account in the shared query cache
  beforeEach(() => { queryClient.clear(); });
  const fillAndSubmit = () => {
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Idea' } });
    fireEvent.change(screen.getByLabelText('Text'), { target: { value: 'Detail.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
  };

  test('signed out: the field is offered with its one-line reason, and is never required', () => {
    open();
    fireEvent.click(screen.getByRole('radio', { name: 'Feedback' }));
    const field = screen.getByLabelText(/Email \(optional\)/);
    expect(field).toHaveAttribute('type', 'email');
    expect(field).not.toBeRequired();
    expect(screen.getByText(/Optional, so we can tell you when this is fixed or answered/)).toBeVisible();
    fillAndSubmit();
    expect(send).toHaveBeenCalledWith('feedback_submit', { kind: 'feedback', title: 'Idea', text: 'Detail.' }, expect.any(Function));
  });

  test('a typed address travels with the report, trimmed, for every type', () => {
    open();
    fireEvent.click(screen.getByRole('radio', { name: 'Feature request' }));
    fireEvent.change(screen.getByLabelText(/Email \(optional\)/), { target: { value: ' me@example.com ' } });
    fillAndSubmit();
    expect(send).toHaveBeenCalledWith('feedback_submit',
      { kind: 'feature', title: 'Idea', text: 'Detail.', contact_email: 'me@example.com' }, expect.any(Function));
  });

  test('signed in: no field, because the account already has the address', async () => {
    queryClient.clear();
    useLive.getState().setConn('live');
    useWiredStore.setState({ queries: new Set([ACCOUNT_STATUS]) });
    query.mockResolvedValue({ signed_in: true, reachable: true, doors: [{ door: 'google', email: 'a@b.co' }] });
    open();
    await screen.findByText(/You are signed in/);
    expect(screen.queryByLabelText(/Email \(optional\)/)).toBeNull();
  });

  test('a new report does not inherit the previous address', () => {
    open();
    fireEvent.click(screen.getByRole('radio', { name: 'Feedback' }));
    fireEvent.change(screen.getByLabelText(/Email \(optional\)/), { target: { value: 'me@example.com' } });
    fillAndSubmit();
    ack(0, true, '', { reference: 'P-AAAA-BBBB' });
    fireEvent.click(screen.getByRole('button', { name: 'Send another' }));
    expect(screen.getByLabelText(/Email \(optional\)/)).toHaveValue('');
  });
});
