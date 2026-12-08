/**
 * The sign-in row (identity design §5 item 1), driven without the host that
 * would answer it: the wired registry and the query door are set directly,
 * the same pattern RunHistory.test.tsx uses. What is asserted here is §5's
 * three states and their exact copy, plus the door each action goes out on —
 * a row that renders right and sends the wrong verb is the failure mode
 * worth a test.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { queryClient } from '../connection/query';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';

const query = vi.fn();
const send = vi.fn();

vi.mock('../connection/connection', () => ({
  connection: {
    query: (...args: unknown[]) => query(...args),
    act: (...args: unknown[]) => send(...args),
  },
}));

const { AccountRow } = await import('./AccountRow');
const { ACCOUNT_STATUS } = await import('./account');

const ACTS = ['account.sign_in', 'account.sign_out', 'account.delete'];
const EMAIL_ACTS = ['account.email_start', 'account.email_verify'];
const DOORS = [
  { door: 'google', email: 'user@example.com' },
  { door: 'github', email: null },
  { door: 'email', email: 'user@example.com' },
];
/** §2.5's ID-4 account: signed in, and not one door holds an address. */
const ID4_DOORS = [{ door: 'github', email: null }];

const answers = (report: unknown) => { query.mockReset().mockResolvedValue(report); };
const serve = (...acts: string[]) =>
  useWiredStore.getState().setFromHello({}, acts, [], undefined, [ACCOUNT_STATUS]);

/** The ack for the call a component just made, so a test can answer it. */
const ackFor = (name: string) => {
  const call = send.mock.calls.find((entry) => entry[0] === name);
  if (!call) throw new Error(`no ${name} call was made`);
  return call[2] as (ok: boolean, why: string, data: unknown) => void;
};

beforeEach(() => {
  queryClient.clear();
  send.mockReset();
  useLive.getState().setConn('live');
  serve(...ACTS);
});

test('signed out: three explicit doors, each sending its own provider — never a default', async () => {
  answers({ signed_in: false, reachable: true, doors: [] });
  render(<AccountRow />);

  await screen.findByText('not signed in');
  const google = screen.getByRole('button', { name: 'Continue with Google' });
  const apple = screen.getByRole('button', { name: 'Continue with Apple' });
  const github = screen.getByRole('button', { name: 'Continue with GitHub' });
  expect(google).toBeEnabled();
  expect(apple).toBeEnabled();
  expect(github).toBeEnabled();
  // Single-button "Sign in" is gone; nothing here can be pressed without
  // naming a door.
  expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();

  fireEvent.click(github);
  expect(send).toHaveBeenCalledWith('account.sign_in', { provider: 'github' }, expect.any(Function));
  expect(send).not.toHaveBeenCalledWith('account.sign_in', { provider: 'google' }, expect.any(Function));

  send.mock.calls[0][2](true, '', { opened: true, provider: 'github' });
  await waitFor(() => expect(google).toBeEnabled());
  fireEvent.click(google);
  expect(send).toHaveBeenCalledWith('account.sign_in', { provider: 'google' }, expect.any(Function));

  // The destructive half of the row is signed-in only. The two other tests
  // that assert this button's absence both set `__voriNative` — they prove
  // §2.8's iOS gate, which is a different reason for it to be missing. This
  // is the one that proves the signed-out branch of `actions()`.
  expect(screen.queryByRole('button', { name: 'Delete account' })).toBeNull();
});

test('signed out: a press that names no door is refused rather than defaulting to Google', async () => {
  // The row can never construct this call itself (every button passes an
  // explicit provider) — this is the wire-level guarantee `SignInParams`
  // enforces in `vori/account.py`, exercised the same way a malformed or
  // future caller would meet it.
  answers({ signed_in: false, reachable: true, doors: [] });
  render(<AccountRow />);
  await screen.findByText('not signed in');
  fireEvent.click(screen.getByRole('button', { name: 'Continue with Apple' }));
  const [name, params] = send.mock.calls[0];
  expect(name).toBe('account.sign_in');
  expect(params).toEqual({ provider: 'apple' });
  expect(params).not.toEqual({});
});

test('signed out: "Continue with email" reaches code entry and signs the row in', async () => {
  answers({ signed_in: false, reachable: true, doors: [] });
  serve(...ACTS, ...EMAIL_ACTS);
  render(<AccountRow />);

  fireEvent.click(await screen.findByRole('button', { name: 'Continue with email' }));
  fireEvent.change(screen.getByLabelText('Email address'), { target: { value: 'robin@ginu.ai' } });
  fireEvent.click(screen.getByRole('button', { name: 'Send code' }));
  expect(send).toHaveBeenCalledWith('account.email_start', { email: 'robin@ginu.ai' }, expect.any(Function));
  ackFor('account.email_start')(true, '', { sent: true, email: 'robin@ginu.ai' });

  const code = await screen.findByLabelText('Code');
  fireEvent.change(code, { target: { value: '123456' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify' }));
  expect(send).toHaveBeenCalledWith('account.email_verify',
    { email: 'robin@ginu.ai', code: '123456' }, expect.any(Function));

  // The email door never carries a provider param — the bearer's absence on
  // the host side is what makes this the sign-in door, not anything sent here.
  answers({ signed_in: true, reachable: true, doors: [{ door: 'email', email: 'robin@ginu.ai' }] });
  ackFor('account.email_verify')(true, '', { added: true, email: 'robin@ginu.ai' });
  await waitFor(() => expect(screen.getByText('email · robin@ginu.ai')).toBeVisible());
});

test('signed in: one line per linked door, the no-email one said plainly', async () => {
  answers({ signed_in: true, reachable: true, doors: DOORS });
  render(<AccountRow />);

  await screen.findByText('google · user@example.com');
  // §2.5's chip splits the line into two elements, so the assertion is on the
  // line's whole text — the copy a person reads, not the tree that draws it.
  const noEmail = screen.getByText((_text, element) =>
    element?.tagName === 'LI' && element.textContent === 'github · no email address');
  expect(noEmail).toBeVisible();
  expect(screen.getByText('email · user@example.com')).toBeVisible();
  expect(screen.queryByText('not signed in')).toBeNull();
  expect(screen.queryByText(/could not reach/)).toBeNull();
});

test('unreachable backend: §5\'s exact line, and no doors guessed from a stale read', async () => {
  answers({ signed_in: true, reachable: false, doors: DOORS });
  render(<AccountRow />);

  await screen.findByText('signed in · could not reach ginu.ai');
  expect(screen.queryByText('google · user@example.com')).toBeNull();
  expect(screen.getByRole('button', { name: 'Sign out' })).toBeEnabled();
});

test('sign out sends its door and reports the reason when it is refused', async () => {
  answers({ signed_in: true, reachable: true, doors: DOORS });
  render(<AccountRow />);
  fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }));

  expect(send).toHaveBeenCalledWith('account.sign_out', {}, expect.any(Function));
  send.mock.calls[0][2](false, 'Vault is read-only');
  expect(await screen.findByRole('alert')).toHaveTextContent('Vault is read-only');
});

test('delete asks first, and §3.1\'s answer names the email when one was held', async () => {
  answers({ signed_in: true, reachable: true, doors: DOORS });
  render(<AccountRow />);
  fireEvent.click(await screen.findByRole('button', { name: 'Delete account' }));

  // §3.1's list, item by item — the four things the erasure job deletes. The
  // relay credential §3.1 also names is asserted absent on purpose: erasure
  // step 4 is still the log-and-continue stub, so the modal must not promise
  // it. Delete that half of the assertion with the stub, not before.
  const modal = screen.getByRole('dialog', { name: 'Delete your Ginu account' });
  expect(modal).toHaveTextContent('your sign-in links (google, apple, github, or a verified email) and the email address they gave us');
  expect(modal).toHaveTextContent('every bug report, feature request and feedback you filed while signed in');
  expect(modal).toHaveTextContent('any log excerpt attached to them');
  expect(modal).toHaveTextContent('any suppression entry for your email address');
  expect(modal).toHaveTextContent('does not remove usage statistics');
  expect(modal).toHaveTextContent('does not delete anything on this computer');
  expect(modal).not.toHaveTextContent('relay');
  // The three sentences §3.1 asks for beyond the list. The last one is the
  // reason the design gives for writing any of this down — "so nobody assumes
  // recovery" — so it is asserted by its meaning, not by a keyword.
  expect(modal).toHaveTextContent('reset the installation identifier instead; that control is further down this page');
  expect(modal).toHaveTextContent('Ginu logs purge --all does that');
  expect(modal).toHaveTextContent('a new account with a new id, and the old reports do not come back');
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Delete my account' }));
  expect(send).toHaveBeenCalledWith('account.delete', {}, expect.any(Function));
  send.mock.calls[0][2](true, '', { emailed: true });
  expect(await screen.findByRole('status')).toHaveTextContent('You will get one confirmation email.');
});

test('an account with no email held gets the other §3.1 answer', async () => {
  answers({ signed_in: true, reachable: true, doors: [{ door: 'github', email: null }] });
  render(<AccountRow />);
  fireEvent.click(await screen.findByRole('button', { name: 'Delete account' }));
  fireEvent.click(screen.getByRole('button', { name: 'Delete my account' }));
  send.mock.calls[0][2](true, '', {});
  expect(await screen.findByRole('status')).toHaveTextContent('Nothing further is needed.');
});

test('a host that serves no account door says so instead of offering one', async () => {
  useWiredStore.getState().setFromHello({}, [], [], undefined, []);
  render(<AccountRow />);

  await screen.findByText('not signed in');
  // Nothing to press, not four disabled buttons — the row does not offer a
  // door this host cannot open.
  expect(screen.queryByRole('button', { name: /Continue with/ })).toBeNull();
  expect(screen.getByText('This server does not support signing in.')).toBeVisible();
  expect(query).not.toHaveBeenCalled();
});

test.each([
  ['no answer at all', undefined],
  ['a payload with no signed_in', { doors: [{ door: 'google', email: 'a@b.c' }] }],
  ['a string where a report belongs', 'signed in, promise'],
])('%s reads as signed out rather than crashing', async (_name, payload) => {
  answers(payload);
  render(<AccountRow />);
  await screen.findByText('not signed in');
  expect(document.body).not.toHaveTextContent('undefined');
});

test('a door this build has never heard of renders as itself', async () => {
  answers({ signed_in: true, reachable: true, doors: [{ door: 'apple', email: 'relay@privaterelay.appleid.com' }] });
  render(<AccountRow />);
  await waitFor(() => expect(screen.getByText('apple · relay@privaterelay.appleid.com')).toBeVisible());
});

/** §2.8: "no sign-in screen, no email-address or code field, no deletion
 *  control" in the iOS bundle. The gate is the shell marker, not a width, so
 *  this renders at desktop size with the marker present — a phone-width
 *  assertion would pass while the bug survived. */
test('§2.8: in the iOS shell the whole section is absent, not merely hidden', async () => {
  (window as unknown as Record<string, unknown>).__voriNative = {};
  try {
    answers({ signed_in: true, reachable: true, doors: ID4_DOORS });
    serve(...ACTS, ...EMAIL_ACTS);
    const { container } = render(<AccountRow />);

    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete account' })).toBeNull();
    // §2.8 names the fields specifically: no place to type an address, and no
    // place to type a code.
    expect(container.querySelector('input[type="email"]')).toBeNull();
    expect(container.querySelector('input[autocomplete="one-time-code"]')).toBeNull();
  } finally {
    delete (window as unknown as Record<string, unknown>).__voriNative;
  }
});

test('§2.8: the same tree without the marker does render, so the gate is the marker alone', async () => {
  answers({ signed_in: true, reachable: true, doors: ID4_DOORS });
  expect(window).not.toHaveProperty('__voriNative');
  render(<AccountRow />);
  expect(await screen.findByText('Sign out')).toBeVisible();
});

test('§2.5: a door with no address is marked, and the two fixes are named in order', async () => {
  answers({ signed_in: true, reachable: true, doors: ID4_DOORS });
  serve(...ACTS, ...EMAIL_ACTS);
  render(<AccountRow />);

  await screen.findByText('Sign out');
  expect(screen.getByText('Set a verified primary email on GitHub and sign in again.')).toBeVisible();
  expect(screen.getByText('Or add a verified email to this account directly.')).toBeVisible();
  // §2.5 says marked, not warned: the chip is the mark, and nothing here is
  // drawn as an error.
  expect(screen.queryByRole('alert')).toBeNull();
});

test('§2.5: an account with one address anywhere gets neither fix', async () => {
  answers({ signed_in: true, reachable: true, doors: DOORS });
  serve(...ACTS, ...EMAIL_ACTS);
  render(<AccountRow />);

  await screen.findByText('google · user@example.com');
  expect(screen.queryByText(/Set a verified primary email/)).toBeNull();
  expect(screen.queryByText('Or add a verified email to this account directly.')).toBeNull();
});

test('§2.9: send a code, spend it, and the row says the address landed', async () => {
  answers({ signed_in: true, reachable: true, doors: ID4_DOORS });
  serve(...ACTS, ...EMAIL_ACTS);
  render(<AccountRow />);

  fireEvent.change(await screen.findByLabelText('Email address'), { target: { value: '  Robin@ginu.ai ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Send code' }));
  // The draft is trimmed before it leaves; §2.4's lowercasing is the host's.
  expect(send).toHaveBeenCalledWith('account.email_start', { email: 'Robin@ginu.ai' }, expect.any(Function));
  expect(screen.queryByLabelText('Code')).toBeNull();

  ackFor('account.email_start')(true, '', { sent: true, email: 'robin@ginu.ai' });
  // The sentence names the address the host mailed, not the draft that was
  // typed — they differ, and the wrong one sends somebody to their inbox
  // looking for a code that is not there.
  const sent = await screen.findByText((_text, element) =>
    element?.tagName === 'P' && (element.textContent ?? '').includes('code sent to robin@ginu.ai'));
  expect(sent).toBeVisible();

  fireEvent.change(screen.getByLabelText('Code'), { target: { value: '123456' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify' }));
  expect(send).toHaveBeenCalledWith('account.email_verify',
    { email: 'robin@ginu.ai', code: '123456' }, expect.any(Function));

  ackFor('account.email_verify')(true, '', { added: true, email: 'robin@ginu.ai' });
  expect(await screen.findByRole('status')).toHaveTextContent('Ginu can email you about a report now.');
});

test('§2.9: a refused code is shown in the host\'s words and costs nothing', async () => {
  answers({ signed_in: true, reachable: true, doors: ID4_DOORS });
  serve(...ACTS, ...EMAIL_ACTS);
  render(<AccountRow />);

  fireEvent.change(await screen.findByLabelText('Email address'), { target: { value: 'robin@ginu.ai' } });
  fireEvent.click(screen.getByRole('button', { name: 'Send code' }));
  ackFor('account.email_start')(true, '', { sent: true, email: 'robin@ginu.ai' });

  fireEvent.change(await screen.findByLabelText('Code'), { target: { value: '000000' } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify' }));
  ackFor('account.email_verify')(false, 'That code is wrong or has expired. Ask for a new one.', {});

  expect(await screen.findByRole('alert'))
    .toHaveTextContent('That code is wrong or has expired. Ask for a new one.');
  // The draft survives the refusal: correcting one digit beats retyping both.
  expect(screen.getByLabelText('Code')).toHaveValue('000000');
});

test('§2.9: half of the pair is no door, so no form is drawn', async () => {
  answers({ signed_in: true, reachable: true, doors: ID4_DOORS });
  serve(...ACTS, 'account.email_start');
  render(<AccountRow />);

  await screen.findByText('Set a verified primary email on GitHub and sign in again.');
  expect(screen.queryByLabelText('Email address')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Send code' })).toBeNull();
});
