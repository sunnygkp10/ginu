import { InlineAlert } from '../components/InlineAlert';
import { Card } from '../components/Card';
import { SectionHeader } from '../components/Header';
import { LoadingLine } from '../components/Loaders';
import { Presence } from '../components/Presence';
/** The sign-in row (identity design §5 item 1, UV-4) — one section, above
 *  the learned fields. Its three states and their exact copy come from §5;
 *  the data path and the reason the browser is not the client are in
 *  `account.ts`.
 *
 *  §2.8 gates the whole section on one platform predicate: the iOS bundle
 *  carries no sign-in screen, no email-address or code field and no deletion
 *  control. That is iOS specifically and not phone width (§5), so the gate is
 *  `isNativeIOSShell` — the shell marker, never a breakpoint — and the
 *  predicate is asked in this component's outer half so no hook can run
 *  behind a condition. `AccountRow.test.tsx` renders the Settings tree with
 *  the marker present and asserts none of it is there. */

import { useState } from 'react';
import { isNativeIOSShell } from '../app/platform';
import { Button } from '../components/Button';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { AddEmail } from './AddEmail';
import { deletionNotice, doorLabel, doorWithoutEmail, noEmailHeld, useAccount } from './account';
import { SignInDoors } from './SignInDoors';
import { BRAND } from '../brand';
import { Tag } from '../components/Tag';

/** §3.1's first step — the honest list, both halves, now that the flow it
 *  describes has landed. §3.1 also names the hosted-relay tenant and host
 *  credential; the erasure job's step 4 is a log-and-continue stub
 *  (`deletion/handler.ts`), so the modal does not promise a revocation
 *  nothing performs. Add it back in the same commit that replaces the stub.
 *
 *  Two deliberate wordings that differ from §3.1's blockquote:
 *  - §3.1 says the identifier reset is "the control is above this one". It is
 *    not: `ProfileGroup` renders `<ResetInstallation/>` last, below this row.
 *    Pointing a person upward at a control that is downward is worse than not
 *    pointing at all, so this says where it actually is.
 *  - §3.1's last paragraph ("a new account with a new id … said in the copy so
 *    nobody assumes recovery") sits outside the blockquote in the design. It
 *    belongs on screen: it is the one sentence there to stop someone deleting
 *    in the belief that signing back in restores their reports. */
const DELETE_COPY = 'This removes, within 30 days: your sign-in links (google, apple, github, or a verified email) and the email address they gave us; every bug report, feature request and feedback you filed while signed in; any log excerpt attached to them; and any suppression entry for your email address. It does not remove usage statistics — those were never attached to your account, so there is nothing to find. To change what they are keyed to, reset the installation identifier instead; that control is further down this page. It does not delete anything on this computer — Ginu logs purge --all does that. Signing in again with the same provider afterwards gives you a new account with a new id, and the old reports do not come back.';

/** §2.5's information chip, §2.4's words. An address Ginu does not have is
 *  not a fault the person made — it is what GitHub reports when a profile
 *  hides it — so this is marked, not warned about, and the fix is stated
 *  underneath rather than implied. */
function DoorLine({ door }: { door: { door: string; email: string | null } }) {
  if (door.email) return <li className="profile-door font-mono text-body text-fg">{doorLabel(door)}</li>;
  // The chip is its own element, so the space between the two is written out
  // rather than left to the flex gap: a gap is not in the text, and what a
  // screen reader or a copy-paste reads must be §5's line, `github · no email
  // address`. A whitespace-only text node is not rendered as a flex item, so
  // it costs nothing on screen.
  return <li className="profile-door font-mono text-body text-fg">
    <span>{door.door} ·</span>{' '}
    <Tag>no email address</Tag>
  </li>;
}

export function AccountRow() {
  if (isNativeIOSShell()) return null;
  return <AccountRowContents />;
}

function AccountRowContents() {
  const account = useAccount();
  const { view, pending, error } = account;
  const [confirming, setConfirming] = useState(false);
  const [notice, setNotice] = useState('');
  const signedIn = view.kind === 'signed-in' || view.kind === 'unreachable';
  // §2.5's two fixes, drawn only where they apply: signed in, and no door
  // gave Ginu an address. `unreachable` has no doors to read, so it says
  // nothing rather than guessing.
  const doors = view.kind === 'signed-in' ? view.doors : [];
  const noEmail = noEmailHeld(doors);
  const providerToFix = doorWithoutEmail(doors);

  const status = () => {
    if (view.kind === 'checking') return <LoadingLine>Checking…</LoadingLine>;
    if (view.kind === 'unreachable') return <p className="font-mono text-body text-fg-muted">signed in · could not reach {BRAND.site.host}</p>;
    if (view.kind === 'signed-in') return view.doors.length
      ? <ul className="profile-doors">
        {view.doors.map((door) => <DoorLine key={`${door.door}-${door.email ?? ''}`} door={door} />)}
      </ul>
      : <p className="font-mono text-body text-fg">signed in</p>;
    return <p className="font-mono text-body text-fg-muted">not signed in</p>;
  };

  const actions = () => {
    if (!signedIn) return <SignInDoors account={account} />;
    return <div className="profile-actions">
      <Button pending={pending === 'out'} disabled={!account.canSignOut || Boolean(pending)} onClick={account.signOut}>
        {pending === 'out' ? 'Signing out…' : 'Sign out'}
      </Button>
      <Button variant="danger" disabled={!account.canDelete || Boolean(pending)} onClick={() => setConfirming(true)}>Delete account</Button>
    </div>;
  };

  return <Card as="section" className="profile-account" aria-labelledby="profile-account-heading">
    <div className="space-y-2xs">
      <SectionHeader id="profile-account-heading">Sign-in</SectionHeader>
      <p className="text-body text-fg-muted">Optional — Ginu works fully signed out.</p>
    </div>
    <div aria-live="polite">{status()}</div>
    {actions()}
    <Presence>{noEmail && <div className="profile-noemail">
      <p className="text-body text-fg-muted">Ginu cannot email you about a report until this account holds an address.</p>
      <p className="text-body text-fg-muted">Set a verified primary email on {providerToFix} and sign in again.</p>
      <p className="text-body text-fg-muted">Or add a verified email to this account directly.</p>
      <AddEmail />
    </div>}</Presence>
    <Presence>{signedIn && !account.canSignOut && <p className="text-body text-fg-muted">This server does not support signing out.</p>}</Presence>
    <Presence>{signedIn && !account.canDelete && <p className="text-body text-fg-muted">This server does not support deleting the account.</p>}</Presence>
    <Presence>{notice && <p role="status" className="text-body text-fg">{notice}</p>}</Presence>
    <Presence>{error && <InlineAlert tone="error" bare className="profile-feedback">{error}</InlineAlert>}</Presence>

    <ConfirmDialog open={confirming} onClose={() => setConfirming(false)} ariaLabel="Delete your Ginu account"
      title="Delete your Ginu account?" variant="danger" pending={Boolean(pending)}
      confirmLabel={pending === 'delete' ? 'Deleting…' : 'Delete my account'}
      onConfirm={() => account.deleteAccount((emailed) => {
        setConfirming(false);
        setNotice(deletionNotice(emailed));
      })}>
      <p className="text-body text-fg-muted">{DELETE_COPY}</p>
    </ConfirmDialog>
  </Card>;
}
