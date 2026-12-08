/**
 * Generates the app's help (src/help/help*.generated.json and
 * ../vori/help_seed/help.json) before anything reads it. Those files are
 * build artefacts, gitignored, so every tool that imports them — the vite
 * dev server, a production build, vitest — calls this on config load.
 * It always regenerates (a few ms) so the output can never be stale against
 * vori-site's guide. Never throws: if the generator fails it logs the reason
 * and carries on, and the import that needs the file fails by name.
 */
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const SCRIPT = fileURLToPath(new URL('./sync-help-source.mjs', import.meta.url));

export function ensureHelp() {
  const r = spawnSync(process.execPath, [SCRIPT, '--quiet'], { encoding: 'utf8' });
  if (r.status !== 0) {
    console.error(`ensure-help: the help generator failed — help.generated.json may be missing or stale\n${r.stderr || r.error || ''}`);
    return false;
  }
  return true;
}
