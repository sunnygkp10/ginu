#!/usr/bin/env node
/**
 * Keyboard bindings live in one registry (src/keys; design notes/
 * the keybindings design §2.1). A handler for a command
 * key subscribes to an action id with `useAction`; it does not listen for a
 * key. This lint fails on a new `addEventListener('keydown'` or a
 * `e.key ===` comparison anywhere outside src/keys, unless the file is on the
 * allow-list below.
 *
 * The allow-list is a ratchet, not a licence: it holds the widget-level keys
 * that are NOT bindable commands (ARIA roving focus, a list's arrows, an
 * inline editor's own Enter/Escape on the input it belongs to). Adding a file
 * here needs a reason that is true. A command a person might want to rebind
 * belongs in the registry instead.
 *
 * `--self-test` proves the rule can go red: it lints a synthetic offender.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';

const ROOT = new URL('..', import.meta.url).pathname;
const SRC = join(ROOT, 'src');

const PATTERNS = [
  { re: /addEventListener\(\s*['"]keydown['"]/, what: "addEventListener('keydown')" },
  { re: /\b(?:e|ev|evt|event)\.key\s*[!=]==/, what: 'a key comparison (e.key ===)' },
];

const WIDGET = 'widget keys local to one control';
const INLINE = "an inline editor's own Enter/Escape on the input it owns";
/** file → why it may read keys itself */
export const ALLOW = {
  'src/screens/settings/Appearance.tsx': 'base and accent radio groups: arrows move the choice inside one group (ARIA radiogroup)',
  'src/app/nav.tsx': 'listbox arrows/Enter/Escape (ARIA)',
  'src/pages/kitScript.ts': 'the page kit runs inside the sandboxed page frame, not the app: its keydown only notices a hand scroll (htmlpad §6.4)',
  'src/components/Dropdown.tsx': 'combobox arrows/Home/End/Enter/Space/Tab on its own trigger (ARIA select-only combobox); Esc goes through overlay.close',
  'src/components/InlineField.tsx': INLINE + ' (a read-then-edit row: Escape returns it to text and is stopped so it never also closes a dialog)',
  'src/components/Draft.tsx': 'slash-command menu arrows and Tab (listbox navigation); Backspace/Delete dismiss a dictated partial',
  'src/components/NavSplit.tsx': 'divider arrows/Home/End (ARIA separator)',
  'src/components/ResizableBoundary.tsx': 'divider arrows/Home/End (ARIA separator)',
  'src/components/SplitPanels.tsx': 'divider arrows/Home/End (ARIA separator)',
  'src/pages/StepList.tsx': 'step rows: Up/Down/Home/End move focus between rows (ARIA roving focus); Enter/Space are the button\'s own',
  'src/pages/PageFrame.tsx': 'forwards ← → to the sandboxed page kit so slide mode turns without a click first; stands down for editable fields, arrow widgets and overlays that own the arrows',
  'src/pages/SeekBar.tsx': 'seek slider arrows step the position (ARIA slider)',
  'src/scratchpad/ImageView.tsx': 'compare slider arrows/Home/End (ARIA slider)',
  'src/components/Segmented.tsx': 'tab arrows/Home/End (ARIA tabs)',
  'src/audio/DeviceList.tsx': 'radio-group arrows move focus only; Space/Enter choose (ARIA radiogroup)',
  'src/components/TimeDuration.tsx': 'stepper arrows and Enter inside its own field',
  'src/extensions/shared/ChipField.tsx': INLINE,
  'src/extensions/surfaces/NewSurfaceCreate.tsx': INLINE,
  'src/extensions/workflows/StepInspector.tsx': INLINE,
  'src/extensions/workflows/fields.tsx': INLINE + ' (read-then-edit text: Enter saves, Escape cancels)',
  'src/ide/TabStrip.tsx': INLINE + ' (tab rename box)',
  'src/search/SearchDialog.tsx': 'combobox arrows and Enter on its own input (ARIA listbox); Esc goes through overlay.close',
  'src/scratchpad/ImageZoom.tsx': 'gallery arrows step images while the viewer is open',
  'src/scratchpad/Mermaid.tsx': 'diagram zoom keys 0 / + / - while the viewer is open',
  'src/screens/home/Landing.tsx': INLINE,
  'src/screens/backlog/BacklogScreen.tsx': 'the item list: Up/Down move the selection, Enter moves focus into the detail, Escape clears it (ARIA list navigation)',
  'src/screens/tasks/TaskDetail.tsx': INLINE + ' (task title)',
  'src/screens/onboarding/Import.tsx': INLINE,
  'src/screens/settings/EngineRules.tsx': INLINE,
  'src/screens/settings/Profile.tsx': INLINE,
  'src/screens/shell/InlineEnd.tsx': INLINE,
  'src/screens/shell/ListMenus.tsx': INLINE,
  'src/screens/shell/PopMenu.tsx': 'menu arrows (ARIA menu)',
  'src/screens/shell/ShellMenu.tsx': INLINE,
  'src/screens/shell/ShellNav.tsx': 'roving focus over the shell list (ARIA)',
  'src/screens/shell/ShellPane.tsx': 'Enter on the stopped-shell pane restarts it (pane-local)',
  'src/screens/work/ArtifactGroups.tsx': INLINE,
  'src/screens/work/WorkScreen.tsx': INLINE,
  'src/terminal/AgentInput.tsx': INLINE,
};

function* walk(dir) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* walk(p);
    else if (/\.(ts|tsx)$/.test(name)) yield p;
  }
}

/** Offences in one file's text: [{ line, what }]. */
export function offences(text) {
  const out = [];
  text.split('\n').forEach((line, i) => {
    if (/^\s*(\/\/|\*|\/\*)/.test(line)) return; // comments may mention keys
    for (const { re, what } of PATTERNS) if (re.test(line)) out.push({ line: i + 1, what });
  });
  return out;
}

export function lint(files) {
  const bad = [];
  for (const [rel, text] of files) {
    if (rel.startsWith('src/keys/') || /\.test\.tsx?$/.test(rel) || rel in ALLOW) continue;
    for (const o of offences(text)) bad.push(`${rel}:${o.line}: ${o.what} outside src/keys`);
  }
  return bad;
}

if (process.argv[1] === new URL(import.meta.url).pathname) {
  if (process.argv.includes('--self-test')) {
    const bad = lint([['src/screens/new/Thing.tsx', "window.addEventListener('keydown', onKey);\nif (e.key === 'Escape') close();"]]);
    if (bad.length !== 2) { console.error('self-test: the lint did not catch a synthetic offender'); process.exit(1); }
    const allowed = lint([['src/keys/dispatch.ts', "window.addEventListener('keydown', f)"], ['src/screens/shell/PopMenu.tsx', "if (e.key === 'Escape') x()"]]);
    if (allowed.length) { console.error('self-test: the lint flagged an exempt file'); process.exit(1); }
    console.log('lint-key-literals self-test ok');
  } else {
    const files = [...walk(SRC)].map((p) => [relative(ROOT, p), readFileSync(p, 'utf8')]);
    const bad = lint(files);
    const stale = Object.keys(ALLOW).filter((rel) => !files.some(([r, t]) => r === rel && offences(t).length));
    for (const rel of stale) bad.push(`${rel}: on the key-literal allow-list but no longer needs to be; remove it`);
    if (bad.length) {
      console.error(`${bad.join('\n')}\n\nSubscribe to a registry action with useAction (src/keys), or — only for a widget-local key — add the file to ALLOW with a true reason.`);
      process.exit(1);
    }
    console.log('lint-key-literals ok');
  }
}
