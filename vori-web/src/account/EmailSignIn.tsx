import { InlineAlert } from '../components/InlineAlert';
import { Presence } from '../components/Presence';
/** §2.6's own door, as a control: "Continue with email" — a code sent to an
 *  address, spent while signed out, which is what turns `email_verify` into
 *  the sign-in door rather than §2.5's add-email form (`account.ts`'s own
 *  comment). Renders only once the host serves both of §2.9's calls; half of
 *  the pair is no door. */

import { Button } from '../components/Button';
import { TextField } from '../components/Field';
import { PendingButton } from '../components/PendingButton';
import { ProviderLogo } from '../themes/providerBrand';
import { useEmailSignIn } from './account';

export function EmailSignIn() {
  const email = useEmailSignIn();
  if (!email.canSignIn) return null;

  const open = email.stage !== 'closed';
  return <>
    <PendingButton type="button" className="signin-door signin-door-email text-body font-medium"
      aria-expanded={open} aria-controls="profile-signin-email-panel" disabled={email.pending}
      onClick={open ? email.cancel : email.open}>
      <ProviderLogo provider="email" />
      <span>Continue with email</span>
    </PendingButton>
    <Presence>{open && <div id="profile-signin-email-panel" className="profile-email-signin">
    {email.stage === 'address' ? <form className="profile-add-email-form" onSubmit={(event) => {
      event.preventDefault();
      email.sendCode();
    }}>
      <label className="text-body text-fg-muted" htmlFor="profile-signin-email-address">Email address</label>
      <TextField id="profile-signin-email-address" size="touch" type="email"
        autoComplete="email" value={email.email} disabled={email.pending}
        onChange={(event) => email.setEmail(event.target.value)} />
      <p className="text-body text-fg-muted">Ginu emails a six-digit code to sign in with.</p>
      <div className="profile-actions">
        <Button pending={email.pending} type="submit" disabled={email.pending || !email.email.trim()}>
          {email.pending ? 'Sending…' : 'Send code'}
        </Button>
        <Button type="button" variant="ghost" disabled={email.pending} onClick={email.cancel}>Cancel</Button>
      </div>
    </form> : <form className="profile-add-email-form" onSubmit={(event) => {
      event.preventDefault();
      email.verify();
    }}>
      <p className="text-body text-fg-muted">Enter the six-digit code sent to <span className="font-mono text-fg">{email.sentTo}</span>. It expires ten minutes after it was sent.</p>
      <label className="text-body text-fg-muted" htmlFor="profile-signin-email-code">Code</label>
      <TextField id="profile-signin-email-code" size="touch" mono inputMode="numeric"
        autoComplete="one-time-code" maxLength={6} value={email.code} disabled={email.pending}
        onChange={(event) => email.setCode(event.target.value)} />
      <div className="profile-actions">
        <Button pending={email.pending} type="submit" disabled={email.pending || !email.code.trim()}>
          {email.pending ? 'Checking…' : 'Verify'}
        </Button>
        <Button type="button" variant="ghost" disabled={email.pending} onClick={email.cancel}>Use a different address</Button>
      </div>
    </form>}
    <Presence>{email.error && <InlineAlert tone="error" bare className="profile-feedback">{email.error}</InlineAlert>}</Presence>
    </div>}</Presence>
  </>;
}
