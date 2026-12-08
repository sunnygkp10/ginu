/**
 * The account: sign-in state and the doors that change it (identity design
 * §5 item 1, UV-4; §2.5's add-a-verified-email is the newest of them).
 *
 * Where the answer comes from, and why it is not this file's business to
 * go and get it: §2.7 puts the account session in the macOS keychain
 * through `vori.storage.secrets`, where the host process reads it beside
 * every other credential. The browser is not the client — §2.1 makes the
 * backend the OAuth client and the system browser the user agent, and the
 * client secrets never leave the server. So vori-web asks the host what it
 * knows, over the same socket every other surface uses:
 *
 *   - `account.status` is a QUERY (memory spec §9.3 — state carries what a
 *     list needs, a click's read is a query, idempotent, freely retried):
 *     `{signed_in, reachable, doors[]}`.
 *   - the doors that change something are registry commands, which the
 *     server exposes as acts (`StateServer.attach_registry`), so they
 *     inherit the ack/replay door unchanged. Five of them: sign in, sign
 *     out, delete, and §2.9's email pair.
 *
 * §2.5's "add a verified email" is the email pair, not the sign-in door: the
 * verify call carries the session so the address attaches to the account
 * already signed in, instead of going through §2.6's resolution. The host
 * refuses the pair outright when nothing is signed in, so the two cannot be
 * confused from here either.
 *
 * A host that serves neither leaves the row in its signed-out shape, and
 * that is the true reading rather than a fallback: nothing in this build
 * can have written a keychain entry, so nobody is signed in.
 */

import { useQuery } from '@tanstack/react-query';
import { useCallback, useState } from 'react';
import type { ActName, ActParams } from 'vori-types';
import { connection } from '../connection/connection';
import { queryClient } from '../connection/query';
import { useLive } from '../store/live';
import { useWired, useWiredStore } from '../store/wired';

export const ACCOUNT_STATUS = 'account.status';
export const ACCOUNT_SIGN_IN = 'account.sign_in';
export const ACCOUNT_SIGN_OUT = 'account.sign_out';
export const ACCOUNT_DELETE = 'account.delete';
/** §2.9's direct email door, as §2.5's "add a verified email to this account
 *  directly". Two commands because it is two calls with a person reading
 *  their inbox in between; the second one is what carries the session. */
export const ACCOUNT_EMAIL_START = 'account.email_start';
export const ACCOUNT_EMAIL_VERIFY = 'account.email_verify';

/** The four doors a sign-in can come through (§2.3, §2.9). The name is the
 *  host's; an unrecognized one renders as itself rather than vanishing. */
export interface AccountDoor {
  door: string;
  email: string | null;
}

/** The host's answer, verbatim.
 *
 *  `reachable` is the host's own reading of ginu.ai, not this page's: the
 *  browser holds no bearer and never calls the backend, so a page that
 *  cannot reach the network has said nothing about whether the account can
 *  be read — and the host, which does hold the session, is the only party
 *  whose "could not reach ginu.ai" means anything.
 *  `picture` is the avatar brief's first fallback source: the
 *  provider's own picture URL, refreshed by `account.py` on every sign-in.
 *  Absent for an account that has only ever signed in through Apple, which
 *  never supplies one — `useAvatarSrc` (avatar.ts) is where that absence
 *  falls through to a preset. */
export interface AccountReport {
  signed_in: boolean;
  reachable: boolean;
  doors: AccountDoor[];
  picture: string | null;
}

/** What the row renders. Three of these are §5's three states; `checking`
 *  is the gap before the host has answered, which is not a state (§5 lists
 *  no copy for it) and is deliberately not rendered as one. */
export type AccountView =
  | { kind: 'checking' }
  | { kind: 'signed-out' }
  | { kind: 'signed-in'; doors: AccountDoor[] }
  | { kind: 'unreachable' };

function asDoor(raw: unknown): AccountDoor | null {
  if (!raw || typeof raw !== 'object') return null;
  const value = raw as Record<string, unknown>;
  const door = typeof value.door === 'string' ? value.door.trim() : '';
  if (!door) return null;
  return { door, email: typeof value.email === 'string' && value.email ? value.email : null };
}

export function asAccountReport(data: unknown): AccountReport | null {
  if (!data || typeof data !== 'object') return null;
  const value = data as Record<string, unknown>;
  if (typeof value.signed_in !== 'boolean') return null;
  const doors = Array.isArray(value.doors)
    ? value.doors.map(asDoor).filter((door): door is AccountDoor => door !== null)
    : [];
  // An older host that does not report reachability is not thereby
  // unreachable — it answered, so we are signed in and can read it.
  return {
    signed_in: value.signed_in,
    reachable: value.reachable !== false,
    doors,
    picture: typeof value.picture === 'string' && value.picture ? value.picture : null,
  };
}

/** One line per linked door, exactly as §5 writes them: `google ·
 *  user@example.com`, `github · no email address`. The no-email case is
 *  a chip, not a warning (§2.5, ID-4). */
export function doorLabel(door: AccountDoor): string {
  return `${door.door} · ${door.email ?? 'no email address'}`;
}

/** §5's mapping, in one place: the report the host sent, or nothing, to the
 *  row's state. A null report is signed-out — see this file's header for
 *  why that is the true reading and not a default. */
export function viewFor(report: AccountReport | null): AccountView {
  if (!report || !report.signed_in) return { kind: 'signed-out' };
  if (!report.reachable) return { kind: 'unreachable' };
  return { kind: 'signed-in', doors: report.doors };
}

/** §2.5's ID-4 case: the account holds no address at all, through any door.
 *
 *  Read off the doors rather than guessed: a door with `email: null` is the
 *  one GitHub gives an account whose address is hidden, and an account whose
 *  every door is like that has nothing for Ginu to email. One address
 *  anywhere is enough — §2.5's two fixes are for the account with no address,
 *  not for the account with one door that has none. */
export function noEmailHeld(doors: AccountDoor[]): boolean {
  return doors.length > 0 && doors.every((door) => door.email === null);
}

/** How a door is spelled in a sentence. §5 writes the door's own lowercase
 *  name on the row (`github · no email address`), but §2.5's fix names the
 *  product — "Set a verified primary email on GitHub" — and an initial
 *  capital gives "Github", which is not what the service is called. A door
 *  this build has never heard of falls back to the capitalised form rather
 *  than being dropped from the sentence. */
const DOOR_SENTENCE_NAMES: Record<string, string> = {
  google: 'Google', github: 'GitHub', apple: 'Apple', email: 'Email',
};

/** The door to name in §2.5's "set a verified primary email on … and sign in
 *  again". Null when every door holds an address, so the copy is not drawn
 *  at all. */
export function doorWithoutEmail(doors: AccountDoor[]): string | null {
  const door = doors.find((entry) => entry.email === null);
  if (!door) return null;
  return DOOR_SENTENCE_NAMES[door.door]
    ?? door.door.charAt(0).toUpperCase() + door.door.slice(1);
}

/** §2.2's OAuth doors, each its own explicit "Continue with …" button — no
 *  picker, no implicit default (ADR 0035: refuse rather than default wider).
 *  One list, so enabling a door is a one-line change here and in
 *  `vori/account.py`'s `STARTABLE_PROVIDERS`, which this order matches. */
export const SIGN_IN_PROVIDERS: readonly string[] = ['google', 'apple', 'github'];

export function continueWithLabel(provider: string): string {
  return `Continue with ${DOOR_SENTENCE_NAMES[provider] ?? provider}`;
}

/** §6.1's pre-submit notice for the feedback sheet, as one pure function so
 *  the three states read in one place.
 *
 *  `doors` is null when the account is not known — signed out, or a host that
 *  serves no `account.status`. §6.1's signed-out sentence is the honest one
 *  there: nothing in such a build can have stored a session, so nobody is
 *  signed in and there is no address to write to.
 *
 *  §5 says this notice is "the only place backend unavailability is
 *  user-visible, alongside the feedback module" — which is why the unreachable
 *  case keeps the signed-out sentence rather than inventing a fourth: the
 *  report is still filed, and still has no reply address this side can name. */
export function feedbackNotice(doors: AccountDoor[] | null): string {
  if (!doors) {
    return 'You are not signed in, so there is no way to email you about this. Your reference will be on screen.';
  }
  const noEmail = doorWithoutEmail(doors);
  if (!noEmail) {
    return 'You are signed in, so Ginu will email you about this. Your reference is on screen too.';
  }
  // §2.5's sentence verbatim, with the door that actually gave no address in
  // it — the design writes it for GitHub, and an account signed in through
  // Apple alone must not be told to go and fix a GitHub setting.
  return `You will not get an email about this — ${noEmail} did not give Ginu a confirmed email address. Your reference will be on screen; write it down.`;
}

/** Design §3.1's two outcomes, by whether the account held an email. */
export function deletionNotice(emailed: boolean): string {
  return emailed
    ? 'Your account is being deleted. You will get one confirmation email.'
    : 'Your account is being deleted. Nothing further is needed.';
}

/** The commands below are registry names (`vori/state/registry.py`), which
 *  the server exposes as acts, and `generate.py` deliberately keeps their
 *  dotted names out of `ActName` — "dotted names (vault.write) are
 *  queries' kin and never reach ActName" — so the union cannot carry them.
 *  This one line is where the two doors meet, and every caller gates on
 *  `useWired` first: a host that does not serve the command never reaches
 *  it. */
function ask(name: string, params: Record<string, unknown>,
             ack: (ok: boolean, why: string, data: unknown) => void): void {
  connection.act(name as ActName, params as ActParams[ActName], ack);
}

function emailedFrom(data: unknown, doors: AccountDoor[]): boolean {
  if (data && typeof data === 'object' && 'emailed' in data) {
    return Boolean((data as Record<string, unknown>).emailed);
  }
  return doors.some((door) => door.email !== null);
}

export interface AccountState {
  view: AccountView;
  /** wired for the three OAuth buttons — they all ride `account.sign_in` */
  canSignIn: boolean;
  /** wired for the email door's own two acts (`useEmailSignIn` re-checks
   *  this independently for its own control; this copy is only for the
   *  row's "this server does not support signing in" fallback, which must
   *  stay hidden while at least one door works) */
  canEmailSignIn: boolean;
  canSignOut: boolean;
  canDelete: boolean;
  /** which action is in flight: `in:<provider>`, `out`, `delete`, or '' */
  pending: string;
  error: string;
  /** the avatar fallback chain's first source (avatar brief);
   *  `null` when signed out, unreachable, or the provider gave none */
  picture: string | null;
  /** every press names its own door explicitly (ADR 0035) */
  signIn: (provider: string) => void;
  signOut: () => void;
  deleteAccount: (onQueued: (emailed: boolean) => void) => void;
}

/** The row's one data source. Nothing is cached client-side: the answer is
 *  the host's, and a sign-in that finishes in the browser changes it out
 *  from under us, so every action invalidates rather than patching. */
export function useAccount(): AccountState {
  const live = useLive((s) => s.conn === 'live');
  const served = useWiredStore((s) => s.queries?.has(ACCOUNT_STATUS) ?? false);
  const status = useQuery<unknown>({
    queryKey: [ACCOUNT_STATUS, {}],
    queryFn: () => connection.query<unknown>(ACCOUNT_STATUS),
    enabled: live && served,
  }, queryClient);
  const canSignIn = useWired({ acts: [ACCOUNT_SIGN_IN] }).wired;
  const canEmailSignIn = useWired({ acts: [ACCOUNT_EMAIL_START, ACCOUNT_EMAIL_VERIFY] }).wired;
  const canSignOut = useWired({ acts: [ACCOUNT_SIGN_OUT] }).wired;
  const canDelete = useWired({ acts: [ACCOUNT_DELETE] }).wired;
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');

  const report = asAccountReport(status.data);
  // A failed read is not "not signed in" with any confidence — but §5 has
  // no copy for it, and inventing a state would be worse than the one
  // reading the rest of the page can act on: the person retries by
  // signing in, which is the only door that would have changed it.
  const view: AccountView = served && status.isPending && live
    ? { kind: 'checking' }
    : viewFor(report);

  const run = useCallback((name: string, what: string, failure: string,
                            params: Record<string, unknown>, done?: (data: unknown) => void) => {
    setPending(what);
    setError('');
    ask(name, params, (ok, why, data) => {
      setPending('');
      if (!ok) {
        setError(why || failure);
        return;
      }
      void queryClient.invalidateQueries({ queryKey: [ACCOUNT_STATUS] });
      done?.(data);
    });
  }, []);

  return {
    view,
    canSignIn,
    canEmailSignIn,
    canSignOut,
    canDelete,
    pending,
    error,
    picture: report?.picture ?? null,
    signIn: (provider) => {
      if (pending) return;
      const name = DOOR_SENTENCE_NAMES[provider] ?? provider;
      run(ACCOUNT_SIGN_IN, `in:${provider}`, `${name} sign-in could not start. Try again.`, { provider });
    },
    signOut: () => { if (!pending) run(ACCOUNT_SIGN_OUT, 'out', 'Could not sign out. Try again.', {}); },
    deleteAccount: (onQueued) => {
      if (pending) return;
      run(ACCOUNT_DELETE, 'delete', 'Could not delete the account. Try again.', {},
        (data) => onQueued(emailedFrom(data, report?.doors ?? [])));
    },
  };
}

/** §2.5's "Or add a verified email to this account directly." */
export interface AddEmailState {
  /** both of §2.9's calls are served — the form needs the pair, not one half */
  canAdd: boolean;
  /** `idle` is the address field; `code` is the field for the code we mailed */
  stage: 'idle' | 'code';
  email: string;
  code: string;
  /** the address the host actually mailed, echoed back after `email_start` */
  sentTo: string;
  pending: boolean;
  error: string;
  notice: string;
  setEmail: (value: string) => void;
  setCode: (value: string) => void;
  sendCode: () => void;
  verify: () => void;
  reset: () => void;
}

/**
 * The two calls, as one form.
 *
 * Nothing is stored until the second call is acknowledged: the address and
 * the code live in this component's state and nowhere else, and the *host* is
 * what writes the keychain link afterwards — the browser never holds a session
 * (§2.7) and has no business knowing one.
 *
 * `sentTo` is the host's echo of what it mailed, not the draft that was typed.
 * The two differ by trimming and by §2.4's lowercasing, and the sentence
 * "we sent a code to X" should name the address the code actually went to.
 *
 * A refusal on either call is shown in the host's words and changes nothing;
 * the drafts stay so the person can correct a digit or an address rather than
 * retype both.
 */
export function useAddEmail(): AddEmailState {
  const canStart = useWired({ acts: [ACCOUNT_EMAIL_START] }).wired;
  const canVerify = useWired({ acts: [ACCOUNT_EMAIL_VERIFY] }).wired;
  const [stage, setStage] = useState<'idle' | 'code'>('idle');
  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [sentTo, setSentTo] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const call = useCallback((name: string, params: Record<string, unknown>,
                            failure: string,
                            done: (data: Record<string, unknown>) => void) => {
    setPending(true);
    setError('');
    ask(name, params, (ok, why, data) => {
      setPending(false);
      if (!ok) {
        setError(why || failure);
        return;
      }
      done(data && typeof data === 'object' ? data as Record<string, unknown> : {});
    });
  }, []);

  return {
    canAdd: canStart && canVerify,
    stage, email, code, sentTo, pending, error, notice,
    setEmail: (value) => { setEmail(value); setError(''); },
    setCode: (value) => { setCode(value); setError(''); },
    sendCode: () => {
      if (pending || !email.trim()) return;
      setNotice('');
      call(ACCOUNT_EMAIL_START, { email: email.trim() },
        'Could not send a code. Try again.', (data) => {
          setSentTo(typeof data.email === 'string' && data.email ? data.email : email.trim());
          setCode('');
          setStage('code');
        });
    },
    verify: () => {
      if (pending || !code.trim()) return;
      setNotice('');
      call(ACCOUNT_EMAIL_VERIFY, { email: sentTo || email.trim(), code: code.trim() },
        'Could not add this email. Try again.', () => {
          // The row reads the doors back from the host, so the invalidation is
          // what draws the new line — this side never patches the list itself.
          void queryClient.invalidateQueries({ queryKey: [ACCOUNT_STATUS] });
          setStage('idle');
          setEmail('');
          setCode('');
          setSentTo('');
          setNotice('Added — Ginu can email you about a report now.');
        });
    },
    reset: () => {
      setStage('idle');
      setCode('');
      setError('');
      setNotice('');
    },
  };
}

/** §2.6's own door: "Continue with email", signed out. The same two calls as
 *  `useAddEmail` above — `email_verify` with no bearer is what makes it the
 *  sign-in door rather than §2.5's add-email form (`vori/account.py`'s own
 *  comment) — so this hook is nearly a duplicate of that one on purpose: the
 *  two forms are used from opposite ends of `signed_in` and never mounted
 *  together, and their success paths differ (this one signs the row in
 *  instead of adding a line to it), so sharing state between them would only
 *  buy a coincidence. */
export interface EmailSignInState {
  canSignIn: boolean;
  /** `closed` is the "Continue with email" button; `address` and `code` are
   *  the two form stages the button opens into. */
  stage: 'closed' | 'address' | 'code';
  email: string;
  code: string;
  sentTo: string;
  pending: boolean;
  error: string;
  open: () => void;
  cancel: () => void;
  setEmail: (value: string) => void;
  setCode: (value: string) => void;
  sendCode: () => void;
  verify: () => void;
}

export function useEmailSignIn(): EmailSignInState {
  const canStart = useWired({ acts: [ACCOUNT_EMAIL_START] }).wired;
  const canVerify = useWired({ acts: [ACCOUNT_EMAIL_VERIFY] }).wired;
  const [stage, setStage] = useState<'closed' | 'address' | 'code'>('closed');
  const [email, setEmail] = useState('');
  const [code, setCode] = useState('');
  const [sentTo, setSentTo] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');

  const call = useCallback((name: string, params: Record<string, unknown>,
                            failure: string,
                            done: (data: Record<string, unknown>) => void) => {
    setPending(true);
    setError('');
    ask(name, params, (ok, why, data) => {
      setPending(false);
      if (!ok) {
        setError(why || failure);
        return;
      }
      done(data && typeof data === 'object' ? data as Record<string, unknown> : {});
    });
  }, []);

  return {
    canSignIn: canStart && canVerify,
    stage, email, code, sentTo, pending, error,
    open: () => setStage('address'),
    cancel: () => {
      setStage('closed');
      setEmail('');
      setCode('');
      setSentTo('');
      setError('');
    },
    setEmail: (value) => { setEmail(value); setError(''); },
    setCode: (value) => { setCode(value); setError(''); },
    sendCode: () => {
      if (pending || !email.trim()) return;
      call(ACCOUNT_EMAIL_START, { email: email.trim() },
        'Email sign-in could not send a code. Try again.', (data) => {
          setSentTo(typeof data.email === 'string' && data.email ? data.email : email.trim());
          setCode('');
          setStage('code');
        });
    },
    verify: () => {
      if (pending || !code.trim()) return;
      call(ACCOUNT_EMAIL_VERIFY, { email: sentTo || email.trim(), code: code.trim() },
        'Email sign-in could not check that code. Try again.', () => {
          // The row reads `signed_in` back from the host, so invalidating is
          // what flips the row to its signed-in view — this side never sets
          // signed-in state itself.
          void queryClient.invalidateQueries({ queryKey: [ACCOUNT_STATUS] });
          setStage('closed');
          setEmail('');
          setCode('');
          setSentTo('');
        });
    },
  };
}
