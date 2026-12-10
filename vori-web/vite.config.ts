import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import type { HttpProxy, Plugin } from 'vite';
import { defineConfig } from 'vite';
import { gitCommit } from './src/build/gitCommit';
import { ensureHelp } from './scripts/ensure-help.mjs';
import { offendingFiles } from './src/build/rootRefs';

/** Strips `//` and block comments from any `.js` file `public/` copied
 *  verbatim into the build's root (audio-capture-worklet.js and
 *  audio-playback-worklet.js today, loaded via a fixed URL rather than
 *  bundled — design.md F10: a real file, not a blob:, because the app's
 *  CSP is script-src 'self'). Rollup never touches `public/`'s copy at
 *  all, so nothing else in this build strips the design commentary these
 *  files carry (release-gate check 3, FR-26: no source comment ships).
 *  Bundled chunks live under outDir/assets/ and are already minified by
 *  Rollup itself; only root-level .js is public/'s untouched copy. String-
 *  literal aware so a `//` inside a quoted value is never mistaken for a
 *  comment. */
function stripPublicWorkletComments(): Plugin {
  function strip(source: string): string {
    let out = '';
    let i = 0;
    const n = source.length;
    let inString: string | null = null;
    while (i < n) {
      const ch = source[i];
      if (inString) {
        out += ch;
        if (ch === '\\' && i + 1 < n) {
          out += source[i + 1];
          i += 2;
          continue;
        }
        if (ch === inString) inString = null;
        i += 1;
        continue;
      }
      if (ch === "'" || ch === '"' || ch === '`') {
        inString = ch;
        out += ch;
        i += 1;
        continue;
      }
      if (ch === '/' && source[i + 1] === '/') {
        const j = source.indexOf('\n', i);
        i = j === -1 ? n : j;
        continue;
      }
      if (ch === '/' && source[i + 1] === '*') {
        const j = source.indexOf('*/', i + 2);
        i = j === -1 ? n : j + 2;
        continue;
      }
      out += ch;
      i += 1;
    }
    return out;
  }

  let outDir = 'dist';
  return {
    name: 'strip-public-worklet-comments',
    apply: 'build',
    configResolved(config) {
      outDir = config.build.outDir;
    },
    closeBundle() {
      for (const name of readdirSync(outDir)) {
        if (extname(name) !== '.js') continue;
        const path = join(outDir, name);
        writeFileSync(path, strip(readFileSync(path, 'utf-8')), 'utf-8');
      }
    },
  };
}

/** Fails a production build outright if the stamp that pairs a bundle with
 *  a server (remote-web-ui R5's whole-repo commit, shown on the About
 *  screen — the same shell-out vori/state/server.py's _git_commit makes for
 *  the server's half) never made it into the emitted bundle — whether
 *  because gitCommit() came back empty (git missing, not a checkout) or the
 *  define got dropped some other way. A wrong or missing stamp defeats the
 *  whole point of showing one: a skewed pairing between bundle and server
 *  must be discoverable, never silently "dev".
 *
 *  This used to guard a SECOND stamp, `__VORI_WEB_TREE__`, read by the
 *  stale-bundle banner. d84839bb deleted the banner and with it the only
 *  thing that consumed the tree hash, but left the define, the declaration
 *  and this check behind — so every production build failed here on a
 *  string that, correctly, no longer reached any chunk. There is nothing to
 *  verify about a stamp nobody displays: the tree hash is gone, not
 *  unchecked. */
function verifyBuildStamp(commit: string): Plugin {
  return {
    name: 'verify-build-stamp',
    apply: 'build',
    generateBundle(_, bundle) {
      if (!commit) {
        throw new Error('vori-web build: gitCommit() returned empty — not a git checkout?');
      }
      const chunks = Object.values(bundle).filter((output) => output.type === 'chunk');
      if (!chunks.some((output) => output.code.includes(commit))) {
        throw new Error(
          `vori-web build: commit ${commit} did not reach any emitted chunk (__VORI_WEB_BUILD__ lost?)`,
        );
      }
    },
  };
}

/** Fails a build served from a path prefix (`--base=/ui/<version>/`, the
 *  per-version phone UI D5) if any
 *  emitted HTML, CSS, JS or manifest still points at the site root. The root
 *  belongs to the legacy bundle, so a leaked `/assets/...` would load the
 *  wrong version's file, and only for some users. Vite rewrites what it owns;
 *  `public/` CSS and string literals are what slip past, and only a build can
 *  see them all. A base of `/` (the desktop build) is exempt. */
function verifyRelocatable(): Plugin {
  let base = '/';
  let outDir = 'dist';
  return {
    name: 'verify-relocatable',
    apply: 'build',
    configResolved(config) {
      base = config.base;
      outDir = config.build.outDir;
    },
    closeBundle() {
      if (base === '/') return;
      const files: Record<string, string> = {};
      const walk = (dir: string) => {
        for (const entry of readdirSync(dir, { withFileTypes: true })) {
          const path = join(dir, entry.name);
          if (entry.isDirectory()) walk(path);
          else files[path] = readFileSync(path, 'utf-8');
        }
      };
      walk(outDir);
      const bad = offendingFiles(files);
      const names = Object.keys(bad);
      if (names.length > 0) {
        const lines = names.map((n) => `  ${n}: ${bad[n].join(', ')}`).join('\n');
        throw new Error(`vori-web build: base ${base} but these still reference the site root:\n${lines}`);
      }
    },
  };
}

/** The engine answers only a caller that has its per-launch key
 *  (vori/state/launch_key.py); a page on the dev server has no way to it, so
 *  the proxy adds it. */
function sendLaunchKey(proxy: HttpProxy.Server): void {
  const add = (req: { setHeader(name: string, value: string): void }) => {
    try {
      const home = process.env.VORI_HOME || join(homedir(), '.vori');
      req.setHeader('X-Vori-Key', readFileSync(join(home, 'run', 'launch-key'), 'utf-8'));
    } catch { /* no engine running */ }
  };
  proxy.on('proxyReq', add);
  proxy.on('proxyReqWs', add);
}

export default defineConfig(({ mode }) => {
  // help.generated.json is a gitignored artefact of vori-site's guide.
  ensureHelp();
  const commit = gitCommit();
  return {
    plugins: [
      react(),
      ...(mode === 'production' ? [verifyBuildStamp(commit), stripPublicWorkletComments(), verifyRelocatable()] : []),
    ],
    define: {
      // Fixture injection exists only in dev builds (frontend-arch §7.2).
      __FIXTURES_ENABLED__: JSON.stringify(mode !== 'production'),
      __VORI_WEB_BUILD__: JSON.stringify(commit),
      // The id this bundle is published under; empty for the desktop build.
      __VORI_UI_BUNDLE__: JSON.stringify(process.env.VORI_UI_BUNDLE ?? ''),
    },
    server: {
      port: 5173,
      proxy: {
        '/ws': { target: 'ws://127.0.0.1:8765', ws: true, configure: sendLaunchKey },
        // browser-audio Step 1's second socket (design.md §1.1) — audio.html
        // (Step 2) dials this directly, so the dev server needs to carry it
        // exactly like /ws does.
        '/audio': { target: 'ws://127.0.0.1:8765', ws: true, configure: sendLaunchKey },
        // the pairing API of a locally-run vori-server (remote-web-ui, in that
        // repo) — dev only; in production the same origin serves both the
        // bundle and /api
        '/api': { target: 'http://127.0.0.1:8080' },
        // stored scratchpad images (vori/scratch_images.py) — originals only
        '/scratch-img': { target: 'http://127.0.0.1:8765', configure: sendLaunchKey },
        // a stored scratchpad page's HTML, as text (vori/pages/serve.py)
        '/page/': { target: 'http://127.0.0.1:8765', configure: sendLaunchKey },
        '/lease-check': { target: 'http://127.0.0.1:8765', configure: sendLaunchKey },
        // uploads go to the session host, same as the socket
        '/attach': { target: 'http://127.0.0.1:8765', configure: sendLaunchKey },
      },
    },
    build: {
      outDir: 'dist',
      chunkSizeWarningLimit: 1200,
      rollupOptions: {
        // Two independent pages (browser-audio design.md, Step 2):
        // audio.html is the capture-only page and shares nothing with the
        // main app's entry — no React, no store, per design.md §2.2.
        input: {
          main: fileURLToPath(new URL('./index.html', import.meta.url)),
          audio: fileURLToPath(new URL('./audio.html', import.meta.url)),
        },
      },
    },
  };
});
