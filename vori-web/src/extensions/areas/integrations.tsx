/**
 * Integrations (`integrationui`, task 28). Everything the app needs to
 * explain this area, in one place: see areas/types.ts for why. There is
 * no route or crumb to register here — the list lives at `/extensions/
 * integrations`, dispatched from `ExtensionsScreen.tsx`'s own `:tab`
 * switch the same way Skills' and Agents' lists are (their own screen
 * entirely, not a page this shell wraps), and its crumb trail is the
 * generic `/extensions/:tab` fallback in `crumbs.tsx`. There is no detail
 * route at all: the design puts a modal there, not a page.
 */

import type { AreaRegistration } from './types';

export const integrationsArea = {
  key: 'integrations',
  infoSurface: 'extensions-integrations',
  askPhrase: 'How do I connect a tool as an integration?',
  docHeading: 'Extensions — Integrations',
  info: {
    title: 'Integrations',
    markdown: `Connections your agents can reach: an MCP server, or a command with a check.

- **+ new integration** asks for the kind first; it can't change later.
- A definition names credential **slots**, never values.
- Paste a secret into its slot on the detail page; it goes to the keychain.
- **Delete** removes the definition, never your keychain entries.`,
  },
  routes: [],
  crumbs: [],
} satisfies AreaRegistration;
