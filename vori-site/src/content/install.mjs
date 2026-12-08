// What the Download section says to type, scan and click. One file, so the
// page, the QR script and the tests read the same values.
//
// The desktop commands carry no invite code: the beta is open, and a code on a
// public page would keep nobody out. The install host is derived from the
// site's own origin (urls.mjs), never typed. Until the install door answers a
// bare host, the commands below are not live; the hand-over note for this
// change says exactly what the door needs.
import { installOrigin } from '../lib/urls.mjs'

export const testflightUrl = 'https://testflight.apple.com/join/p2rXDfJc'
// Google Play beta: join the testers group first, then opt in on Play.
export const androidGroupUrl = 'https://groups.google.com/g/ginu-testers'
export const androidOptInUrl = 'https://play.google.com/apps/testing/ai.ginu.android'

const mac = `curl -fsSL ${installOrigin} | sh`
const windows = `irm ${installOrigin} | iex`

export const desktop = [
  {
    id: 'macos',
    icon: 'apple',
    label: 'macOS',
    shell: 'Terminal',
    command: mac,
    steps: [
      'Open Terminal and paste the command. It downloads Ginu, checks it and installs it.',
      'Ginu opens when it finishes. Accept the agreement.',
      'Sign in to the Claude Code, Codex or Gemini CLI you already use.',
    ],
  },
  {
    id: 'windows',
    icon: 'windows',
    label: 'Windows',
    shell: 'PowerShell',
    command: windows,
    steps: [
      'Open PowerShell and paste the command. It downloads Ginu, checks it and installs it for your account.',
      'Ginu opens when it finishes. Accept the agreement.',
      'Sign in to the Claude Code, Codex or Gemini CLI you already use.',
    ],
  },
  {
    id: 'linux',
    icon: 'linux',
    label: 'Linux',
    shell: 'a terminal',
    command: mac,
    steps: [
      'Paste the command into a terminal (64-bit Intel/AMD, x86_64 only). It installs the .deb on Debian and Ubuntu, and an AppImage elsewhere.',
      'Ginu opens when it finishes. Accept the agreement.',
      'Sign in to the Claude Code, Codex or Gemini CLI you already use.',
    ],
  },
]

export const mobile = {
  ios: {
    id: 'ios',
    icon: 'apple',
    label: 'iOS',
    url: testflightUrl,
    qr: '/download/qr-ios.svg',
    steps: [
      'Install Apple’s TestFlight app from the App Store.',
      'Scan the code with your iPhone camera, or tap the link.',
      'Accept the invitation, then install Ginu from TestFlight.',
    ],
  },
  android: {
    id: 'android',
    icon: 'android',
    label: 'Android',
    note: 'Open beta on a Google Play testing track, not published to Google Play. You need an Android phone and a Google account.',
    groupUrl: androidGroupUrl,
    groupQr: '/download/qr-android-group.svg',
    optInUrl: androidOptInUrl,
    optInQr: '/download/qr-android-optin.svg',
    // Two steps, shown one at a time: only one QR is ever on screen, so a camera
    // can't pick up the wrong one.
    steps: [
      { tab: 'Join the testers group', title: 'Step 1: join the testers group', body: 'Use the Google account you use on Play. Anyone can join, and members can’t see each other.', cta: 'Join the testers group', qrAlt: 'QR code for the Ginu testers group on Google Groups' },
      { tab: 'Opt in and install', title: 'Step 2: opt in on Google Play and install', body: 'Accept the invitation, then install Ginu from Google Play.', cta: 'Opt in on Google Play', qrAlt: 'QR code for the Ginu opt-in page on Google Play' },
    ],
  },
}
