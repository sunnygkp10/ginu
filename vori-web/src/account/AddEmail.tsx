import { InlineAlert } from '../components/InlineAlert';
import { Presence } from '../components/Presence';
/** §2.5's second fix, as a control: "Or add a verified email to this account
 *  directly." The two calls and every refusal sentence live in `account.ts`;
 *  this file is the form and nothing else.
 *
 *  It appears only where §2.5 puts it — on the sign-in row, while signed in,
 *  when a door gave no address — and only when the host serves both of §2.9's
 *  calls. Half of a pair is not a door: a form that can mail a code and not
 *  spend it is worse than no form. */

import { Button } from '../components/Button';
import { TextField } from '../components/Field';
import { useAddEmail } from './account';

export function AddEmail() {
  const add = useAddEmail();
  if (!add.canAdd) return null;

  return <div className="profile-add-email">
    <Presence>{add.notice && <p role="status" className="text-body text-ok">{add.notice}</p>}</Presence>
    {add.stage === 'idle' ? <form className="profile-add-email-form" onSubmit={(event) => {
      event.preventDefault();
      add.sendCode();
    }}>
      <label className="text-body text-fg-muted" htmlFor="profile-add-email-address">Email address</label>
      <TextField id="profile-add-email-address" size="touch" type="email"
        autoComplete="email" value={add.email} disabled={add.pending}
        onChange={(event) => add.setEmail(event.target.value)} />
      <p className="text-body text-fg-muted">Ginu emails a six-digit code to the address you type, and the code has to come back before the address is added.</p>
      <Button pending={add.pending} type="submit" disabled={add.pending || !add.email.trim()}>
        {add.pending ? 'Sending…' : 'Send code'}
      </Button>
    </form> : <form className="profile-add-email-form" onSubmit={(event) => {
      event.preventDefault();
      add.verify();
    }}>
      <p className="text-body text-fg-muted">Enter the six-digit code sent to <span className="font-mono text-fg">{add.sentTo}</span>. It expires ten minutes after it was sent.</p>
      <label className="text-body text-fg-muted" htmlFor="profile-add-email-code">Code</label>
      <TextField id="profile-add-email-code" size="touch" mono inputMode="numeric"
        autoComplete="one-time-code" maxLength={6} value={add.code} disabled={add.pending}
        onChange={(event) => add.setCode(event.target.value)} />
      <div className="profile-actions">
        <Button pending={add.pending} type="submit" disabled={add.pending || !add.code.trim()}>
          {add.pending ? 'Checking…' : 'Verify'}
        </Button>
        <Button type="button" variant="ghost" disabled={add.pending} onClick={add.reset}>Use a different address</Button>
      </div>
    </form>}
    <Presence>{add.error && <InlineAlert tone="error" bare className="profile-feedback">{add.error}</InlineAlert>}</Presence>
  </div>;
}
