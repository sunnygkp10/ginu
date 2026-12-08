#!/usr/bin/env node
/**
 * The info-panel surface table, shared by lint-info-panel-content.mjs and
 * the help sync (sync-help-source.mjs): which docs/info-panel-copy.md
 * heading belongs to which InfoSurface key, and the parsers that read a
 * Title/Body out of the doc and out of a registered Extensions area.
 * One table, so the help page's surface map and the panel lint can never
 * disagree about which surfaces exist.
 */

import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

export const ROOT = new URL('../..', import.meta.url).pathname;
export const DOC = join(ROOT, 'docs/info-panel-copy.md');
export const CONTENT_TS = join(ROOT, 'vori-web/src/infopanel/content.ts');
const AREAS_DIR = join(ROOT, 'vori-web/src/extensions/areas');

// doc "## Heading" → surface key, for the hand-maintained (non-area) surfaces
export const DOC_HEADING_TO_KEY = {
  Projects: 'work-projects',
  Products: 'work-products',
  Product: 'work-product',
  Project: 'work-project',
  'Stage file': 'work-stage',
  Agents: 'agents',
  Tasks: 'tasks',
  Backlog: 'backlog',
  History: 'tasks-history',
  Shell: 'shell',
  Scratchpad: 'scratchpad',
  Commands: 'commands',
  Memory: 'memory',
  Shortcuts: 'shortcuts',
  Permissions: 'permissions',
  Profile: 'profile',
  Feedback: 'feedback',
  Voice: 'voice',
  Appearance: 'appearance',
  Engine: 'engine',
  Updates: 'updates',
  Home: 'home',
  Search: 'search',
  Remote: 'remote',
  Settings: 'settings',
  Connections: 'connections',
  Machine: 'machine',
  Extensions: 'extensions',
  'Extensions — Settings': 'extensions-settings',
  // onboarding design §12.3
  'Onboarding — Agreement': 'onboarding-gate',
  'Onboarding — Prerequisites': 'onboarding-prereqs',
  'Onboarding — Engine': 'onboarding-engine',
  'Onboarding — Import': 'onboarding-import',
  'Onboarding — Finish': 'onboarding-finish',
  'Settings — Data': 'settings-data',
  'Extensions — Vocabulary': 'extensions-vocabulary',
  'Extensions — Workflow runs': 'extensions-workflow-runs',
  'VS Code chat': 'vscode-chat',
  Help: 'help',
  'Attention panel': 'attention',
  'More tab': 'more-tab',
  'Live tab': 'live',
  'Library tab': 'library',
};

export function parseDoc(text, headingToKey) {
  const entries = {};
  const sections = text.split(/^## /m).slice(1);
  for (const section of sections) {
    const heading = section.slice(0, section.indexOf('\n')).trim();
    const key = headingToKey[heading];
    if (!key) continue;
    const titleMatch = section.match(/\*\*Title:\*\*\s*(.+)/);
    const bodyMatch = section.match(/\*\*Body:\*\*\s*\n\n([\s\S]*?)\n\n---/);
    if (!titleMatch || !bodyMatch) {
      throw new Error(`lint-info-panel-content: couldn't find Title/Body for "${heading}" in ${DOC}`);
    }
    entries[key] = { title: titleMatch[1].trim(), markdown: bodyMatch[1].trim() };
  }
  return entries;
}

/** Every `<area>.tsx` (or `.ts`) under areas/, other than the registry's
 *  own plumbing files, is one area's registration — its `docHeading`,
 *  `infoSurface` and `info: { title, markdown }` are read straight out
 *  of the file text, the same way parseContentTs reads content.ts. */
export function parseAreaFiles() {
  const entries = {};
  const headings = {};
  const skip = new Set(['index.ts', 'types.ts']);
  for (const file of readdirSync(AREAS_DIR)) {
    if (skip.has(file) || !/\.tsx?$/.test(file)) continue;
    const text = readFileSync(join(AREAS_DIR, file), 'utf8');
    const infoSurfaceMatch = text.match(/infoSurface:\s*'([^']*)'/);
    const docHeadingMatch = text.match(/docHeading:\s*'([^']*)'/);
    const infoMatch = text.match(/info:\s*{\s*title:\s*'([^']*)',\s*markdown:\s*`((?:[^`\\]|\\.)*)`\s*,?\s*}/);
    if (!infoSurfaceMatch || !docHeadingMatch || !infoMatch) {
      throw new Error(`lint-info-panel-content: couldn't find a registration (key/infoSurface/docHeading/info) in ${file}`);
    }
    const key = infoSurfaceMatch[1];
    headings[docHeadingMatch[1]] = key;
    entries[key] = { title: infoMatch[1], markdown: infoMatch[2].replace(/\\`/g, '`') };
  }
  return { entries, headings };
}

/** Every surface: doc heading → key, the hand-kept map plus each registered area. */
export function surfaceHeadings() {
  return { ...DOC_HEADING_TO_KEY, ...parseAreaFiles().headings };
}
