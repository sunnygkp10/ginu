#!/usr/bin/env node
/**
 * Stale-check for src/infopanel/content.ts (same idea as
 * vori-types/generate.py's --check for schema.ts): content.ts is
 * hand-authored rather than parsed from the doc at runtime, so this is
 * what keeps it honest. It re-extracts the Title/Body of every surface
 * from wherever it's actually authored — content.ts itself for the
 * hand-maintained surfaces, or that area's own file under
 * src/extensions/areas/ for a registered Extensions area (skills,
 * surfaces, agents, and whatever's added there next) — and fails the
 * build the moment either drifts from docs/info-panel-copy.md.
 *
 * Registered areas are discovered by reading every file in
 * src/extensions/areas/ (other than index.ts and types.ts), not by a
 * hand-maintained map here — that map was exactly the thing that drifted
 * out of sync across branches and is the reason this registry exists.
 */

import { readFileSync } from 'node:fs';
import { CONTENT_TS, DOC, DOC_HEADING_TO_KEY, parseAreaFiles, parseDoc } from './info-panel-surfaces.mjs';

function parseContentTs(text, knownKeys) {
  const entries = {};
  const entryPattern = /(?:'([\w-]+)'|\b(\w[\w-]*))\s*:\s*{\s*title:\s*'([^']*)',\s*markdown:\s*`((?:[^`\\]|\\.)*)`\s*,?\s*}/g;
  for (const m of text.matchAll(entryPattern)) {
    const key = m[1] ?? m[2];
    if (!knownKeys.has(key)) continue;
    entries[key] = { title: m[3], markdown: m[4].replace(/\\`/g, '`') };
  }
  return entries;
}

const { entries: areaEntries, headings: areaHeadings } = parseAreaFiles();
const headingToKey = { ...DOC_HEADING_TO_KEY, ...areaHeadings };

const docEntries = parseDoc(readFileSync(DOC, 'utf8'), headingToKey);
const codeEntries = {
  ...parseContentTs(readFileSync(CONTENT_TS, 'utf8'), new Set(Object.values(DOC_HEADING_TO_KEY))),
  ...areaEntries,
};

/** The panel's ceiling (project CLAUDE.md, docs/info-panel-copy.md "How a
 *  panel is written"): words as rendered, so bullet dashes, bold and code
 *  markers don't count and the title isn't part of it. A ceiling, not a
 *  target; the detail a panel can't hold belongs in its guide article. */
export const PANEL_WORD_CEILING = 60;
export const renderedWords = (markdown) =>
  markdown.replace(/^\s*[-*]\s+/gm, '').replace(/[*`]/g, '').split(/\s+/).filter(Boolean).length;

const failures = [];
for (const [key, entry] of Object.entries(codeEntries)) {
  const words = renderedWords(entry.markdown);
  if (words > PANEL_WORD_CEILING) {
    failures.push(`'${key}' is ${words} words — the ceiling is ${PANEL_WORD_CEILING}; move the rest into its guide article`);
  }
}
for (const key of Object.values(headingToKey)) {
  const fromDoc = docEntries[key];
  const fromCode = codeEntries[key];
  if (!fromDoc) { failures.push(`'${key}' is registered but has no matching section in ${DOC}`); continue; }
  if (!fromCode) { failures.push(`'${key}' is in ${DOC} but missing from its registration`); continue; }
  if (fromDoc.title !== fromCode.title) {
    failures.push(`'${key}' title drifted — doc: "${fromDoc.title}" · code: "${fromCode.title}"`);
  }
  if (fromDoc.markdown !== fromCode.markdown) {
    failures.push(`'${key}' body drifted from docs/info-panel-copy.md — re-copy it into its registration`);
  }
}

if (failures.length) {
  console.error('lint-info-panel-content: panel copy is out of sync with docs/info-panel-copy.md, or over its ceiling\n');
  failures.forEach((f) => console.error(`  - ${f}`));
  process.exit(1);
}
