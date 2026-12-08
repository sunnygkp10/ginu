// Unit tests for the connection layer (remote-web-ui task 8 onward). A
// light DOM, because `Connection` touches `document`, `WebSocket` and
// `performance` — never a real socket: transports are faked at the
// `Transport` seam.
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';
import { ensureHelp } from './scripts/ensure-help.mjs';

// help.generated.json is a gitignored artefact of vori-site's guide.
ensureHelp();

export default defineConfig({
  resolve: {
    alias: { 'vori-types': fileURLToPath(new URL('../vori-types/src/index.ts', import.meta.url)) },
  },
  // Same build-time constants vite.config.ts stamps into the real bundle
  // (frontend-arch §7.2, the build-stamp comment there) — fixed stand-ins
  // here, since there's no real build commit or tree hash under test.
  define: {
    __FIXTURES_ENABLED__: 'true',
    __VORI_WEB_BUILD__: JSON.stringify('test-build'),
    __VORI_UI_BUNDLE__: JSON.stringify(''),
    __VORI_WEB_TREE__: JSON.stringify('test-tree'),
  },
  test: {
    environment: 'happy-dom',
    // .tsx alongside .ts (extshell brief): component tests land as
    // co-located *.test.tsx from here on, same convention as the
    // pure-function *.test.ts files already in the repo.
    include: ['src/**/*.test.{ts,tsx}'],
    setupFiles: ['./src/testSetup.ts'],
  },
});
