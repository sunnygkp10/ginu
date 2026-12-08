/** The explicit sign-in choices (§2.2, §2.9) — one button per OAuth door plus
 *  the email door's own control — shared between the profile row and the
 *  remote-connections gate so both read the same list and neither can drift
 *  to an implicit default (ADR 0035). */

import { PendingButton } from '../components/PendingButton';
import { PROVIDER_BRAND_STYLE, ProviderLogo } from '../themes/providerBrand';
import { continueWithLabel, SIGN_IN_PROVIDERS, type AccountState } from './account';
import { EmailSignIn } from './EmailSignIn';
import './signin.css';

export function SignInDoors({ account }: { account: AccountState }) {
  if (!account.canSignIn && !account.canEmailSignIn) {
    return <p className="text-body text-fg-muted">This server does not support signing in.</p>;
  }
  return <div className="signin-doors">
    {account.canSignIn && SIGN_IN_PROVIDERS.map((provider) => (
      <PendingButton pending={account.pending === `in:${provider}`} key={provider} type="button"
        className="signin-door text-body font-medium" style={PROVIDER_BRAND_STYLE[provider]}
        disabled={Boolean(account.pending)} onClick={() => account.signIn(provider)}>
        <ProviderLogo provider={provider} />
        <span>{account.pending === `in:${provider}` ? 'Opening your browser…' : continueWithLabel(provider)}</span>
      </PendingButton>
    ))}
    <EmailSignIn />
  </div>;
}
