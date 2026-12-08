// The product's public names, in one place: the Names sheet of the
// vori → Ginu rename.
//
// Anything a person can read, type or be sent — the name, a host, a mail
// address, the URL scheme, an app identifier — comes from here, not from a
// literal. The same values live in `vori/brand.py` (the Mac side) and in
// vori-server's `packages/protocol/src/brand.ts`; change all three together.
// `scripts/test_brand.py` checks the two in this repo agree.
//
// What deliberately keeps the old name (the Python package, VORI_*
// env vars, ~/.vori, CSS classes, theme ids, localStorage keys, @vori/*,
// stack and table names) is listed in scripts/brand-allowlist.txt, which
// `scripts/brand_leaks.sh` reads.

const SITE_HOST = 'ginu.ai';
const SITE_ORIGIN = `https://${SITE_HOST}`;

export const BRAND = {
  /** The name in prose, UI and logo. Always `Ginu`: never `GINU`, never `ginu` in a sentence. */
  name: 'Ginu',

  site: {
    host: SITE_HOST,
    origin: SITE_ORIGIN,
  },
  install: {
    host: 'get.ginu.ai',
    origin: 'https://get.ginu.ai',
  },
  /** Relay and TURN. */
  relay: {
    host: 'remote.ginu.ai',
    origin: 'https://remote.ginu.ai',
  },
  api: {
    host: 'api.ginu.ai',
    origin: 'https://api.ginu.ai',
    /** The same API reached through the site, which is what the desktop's API_BASE_URL points at. */
    viaSite: `${SITE_ORIGIN}/api`,
  },
  releases: {
    baseUrl: SITE_ORIGIN,
    updateFeed: `${SITE_ORIGIN}/releases/latest/tauri.json`,
  },
  oauthCallback: {
    google: `${SITE_ORIGIN}/api/auth/callback/google`,
    apple: `${SITE_ORIGIN}/api/auth/callback/apple`,
    github: `${SITE_ORIGIN}/api/auth/callback/github`,
  },
  mail: {
    support: 'support@ginu.ai',
    security: 'security@ginu.ai',
    hello: 'hello@ginu.ai',
    noreply: 'noreply@ginu.ai',
    /** SES custom MAIL FROM domain. */
    mailFromDomain: 'mail.ginu.ai',
  },
  /** Stable and unhashed, so mail already sent keeps its logo. */
  emailMarkUrl: `${SITE_ORIGIN}/brand/ginu-mark.png`,

  desktop: {
    productName: 'Ginu',
    appBundle: 'Ginu.app',
    mainBinaryName: 'ginu-desktop',
    windowsExe: 'ginu-desktop.exe',
    /** Folder under %LOCALAPPDATA%. */
    windowsInstallDir: 'Ginu',
    bundleId: 'ai.ginu.app',
  },
  iosBundleId: 'ai.ginu.ios',
  androidApplicationId: 'ai.ginu.android',

  urlScheme: 'ginu',
  /** `ginu://` — the scheme with its separator, for building and matching links. */
  urlPrefix: 'ginu://',
  autostartLabel: 'ai.ginu.autostart',
  keychainServicePrefix: 'ginu/',
  token: {
    issuer: 'ginu.ai',
    audience: 'remote.ginu.ai',
  },
  cliCommand: 'ginu',

  wake: {
    word: 'Ginu',
    /** What the recogniser actually wrote for "Ginu" (transcript). No `vori` alias. */
    aliases: ['genu', 'jino', 'gino', 'geno'],
    /** The Whisper initial prompt opens with this. */
    promptOpening: 'Ginu here',
  },

  release: {
    /** `Ginu-{version}-{arch}.dmg` */
    dmgPrefix: 'Ginu',
    /** `Ginu {version}` */
    volumePrefix: 'Ginu',
  },

  vscode: {
    name: 'ginu',
    displayName: 'Ginu',
    publisher: 'ginu',
    /** Command and setting ids: `ginu.start`, `ginu.launchCommand`, … */
    idPrefix: 'ginu.',
  },
} as const;

export function dmgName(version: string, arch: string): string {
  return `${BRAND.release.dmgPrefix}-${version}-${arch}.dmg`;
}

export function dmgVolumeName(version: string): string {
  return `${BRAND.release.volumePrefix} ${version}`;
}
