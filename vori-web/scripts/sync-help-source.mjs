#!/usr/bin/env node
/**
 * Builds the app's help from vori-site's guide — the one set of articles —
 * so the help page and vori's own `taskctl help` lookup never carry a
 * second, hand-typed copy. The guide's modules are imported directly
 * (`guideSource`, `guideGroups` from vori-site/src/content/guide.mjs), the
 * way sync-legal-source.mjs imports the site's token resolver, so the two
 * can't quietly diverge.
 *
 * What the app gets is narrower than the site (in-app help design note,
 * "Open problem"): an item marked `app:'omit'` (guide-marks.mjs) is
 * dropped, an article whose status is `planned` is dropped whole, and the
 * site-only furniture — diagrams, visuals, the command lookup — never
 * arrives. Each article is normalised to `{slug, title, summary, blocks}`
 * with blocks `{id, heading, md}`: the unit the page anchors to and the
 * brain fetches. Product name, origin and support address come from
 * vori-site/entity.json into `meta`; nothing in the app types them, and
 * the name in the guide's prose is rewritten from it (applyName).
 *
 * `surfaces` maps every info-panel key to its panel copy and the guide
 * articles that explain it. An article's `panels` list gives most of that;
 * SURFACE_ARTICLES below declares the rest by hand, including surfaces the
 * guide does not cover at all (an empty list). A key in neither fails the
 * sync: an unresolved surface refuses rather than borrowing a nearby
 * article (ADR 0035).
 *
 * Writes two byte-identical files (plus help.meta.generated.json): src/help/help.generated.json for the
 * page and ../vori/help_seed/help.json for the brain.
 *
 * The outputs are GENERATED and gitignored — never committed, so they can
 * never merge-conflict. They are produced automatically: vite (dev, build)
 * and vitest run this on config load, `pnpm build` and `pnpm lint` run it
 * first, `vori/help.py` runs it on first use if the seed is missing, and
 * scripts/runtime_tree.py runs it before packaging.
 *
 * Plain (no flag): writes the outputs and prints what it kept — reading that
 * list is part of cutting a release (the honest limit: nothing mechanical can
 * tell a kept sentence is true).
 * `--quiet`: write, print nothing (what the automatic callers use).
 * `--check` (wired into `pnpm lint`): build and validate in memory, write
 * nothing, fail if the generator does not run cleanly.
 */
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import path from 'node:path';
import { DOC, parseDoc, surfaceHeadings } from './info-panel-surfaces.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.join(HERE, '..', '..');
const SITE_ROOT = path.join(REPO, 'vori-site');
// Just `meta`, for the Ask vori button in the info panel shell: the main
// bundle must not import the whole guide to learn the product's name.
export const META_OUTPUT = path.join(HERE, '..', 'src', 'help', 'help.meta.generated.json');
export const OUTPUTS = [
  path.join(HERE, '..', 'src', 'help', 'help.generated.json'),
  path.join(REPO, 'vori', 'help_seed', 'help.json'),
];

// Surfaces no guide article names in its `panels`, and the articles that
// explain them. An empty list is a declared "the guide has nothing on this;
// the panel is all there is", not a gap. Every surface now has at least its
// own `panel-<key>` section (guide-lessons.mjs), so none is empty today.
export const SURFACE_ARTICLES = {
  'onboarding-gate': ['quickstart'],
  'onboarding-prereqs': ['quickstart'],
  'onboarding-engine': ['quickstart'],
  'onboarding-import': ['quickstart'],
  'onboarding-finish': ['quickstart'],
  'settings-data': ['reference'],
  shortcuts: ['reference'],
  permissions: ['settings', 'reference'],
  voice: ['settings', 'owner-detection'],
  feedback: ['troubleshooting'],
  backlog: ['tasks'],
  'tasks-history': ['tasks'],
  profile: ['settings'],
  search: ['conversation'],
  updates: ['settings'],
  'vscode-chat': ['conversation'],
  help: ['reference'],
  'more-tab': ['phone'],
  live: ['phone'],
  library: ['phone'],
  'extensions-workflow-runs': ['extensions'],
};

const toUrl = (p) => pathToFileURL(p).href;
const separators = /\s[—·]\s/g;
const sameHeading = (a, b) => a.replace(separators, ' — ') === b.replace(separators, ' — ');

export async function loadSource() {
  const { guideSource, guideGroups } = await import(toUrl(path.join(SITE_ROOT, 'src/content/guide.mjs')));
  const { omitted, text } = await import(toUrl(path.join(SITE_ROOT, 'src/content/guide-marks.mjs')));
  const entity = JSON.parse(readFileSync(path.join(SITE_ROOT, 'entity.json'), 'utf8'));
  return { guideSource, guideGroups, omitted, text, entity, panelDoc: readFileSync(DOC, 'utf8') };
}

/** Site-relative links: a guide link becomes an in-app one when its target
 *  survived the filter, plain text when it did not (never a dead link);
 *  any other site path is pinned to the site's own origin. */
export function rewriteLinks(md, { kept, origin }) {
  return md.replace(/\[([^\]]+)\]\((\/[^)\s]*)\)/g, (whole, label, href) => {
    const guide = href.match(/^\/guide\/([a-z0-9-]+)\/?(?:#([\w-]+))?$/);
    if (guide) {
      const [, slug, anchor] = guide;
      const blocks = kept.get(slug);
      if (!blocks || (anchor && !blocks.has(anchor))) return label;
      return `[${label}](/help/${slug}${anchor ? `#${anchor}` : ''})`;
    }
    if (href.startsWith('/guide')) return label;
    return `[${label}](${origin}${href})`;
  });
}

/** The product name, from entity.json, in place of each standalone word
 *  `vori` in prose — so a rename is: edit entity.json, run the sync, commit.
 *  What is typed rather than said keeps its spelling: code spans
 *  (`taskctl`, `/remote off`), paths (`~/.vori`), hosts (`vori.dev`) and
 *  compounds (`vori-web`). */
export function applyName(md, name) {
  return md
    .split(/(`[^`]*`)/)
    .map((part, i) => (i % 2 ? part : part.replace(/(^|[^\w/.~@-])vori(?![\w/@-]|\.\w)/g, (_, before) => `${before}${name}`)))
    .join('');
}

export function buildHelp({ guideSource, guideGroups, omitted, text, entity, panelDoc }) {
  const counts = { planned: 0, 'site-only': 0 };
  const drop = (item) => {
    if (!omitted(item)) return false;
    counts[item.why] += 1;
    return true;
  };
  const keep = (items) => items.filter((item) => !drop(item)).map(text);

  const articles = [];
  for (const source of guideSource) {
    if (source.status === 'planned') { counts.planned += 1; continue; }
    if (drop(source)) continue;
    const blocks = [];
    const add = (id, heading, md) => { if (md.trim()) blocks.push({ id, heading, md: md.trim() }); };
    add('overview', 'What this covers', `**Outcome:** ${source.outcome}\n\n**Before you begin:** ${source.before}`);
    add('steps', 'Steps', keep(source.steps).map((step, i) => `${i + 1}. ${step}`).join('\n'));
    add('try-it', 'Example', `> ${source.example.prompt}\n\n${source.example.result}`);
    for (const section of source.sections) {
      if (drop(section)) continue;
      add(section.id, section.title, keep(section.body).join('\n\n'));
    }
    if (source.issues) {
      const issues = source.issues.filter((issue) => !drop(issue));
      add('symptoms', 'Find your symptom', issues.map((issue) => `**${issue.symptom}**\n\n**Cause:** ${issue.cause} **Fix:** ${issue.fix}`).join('\n\n'));
    }
    add('notes', 'Notes', keep(source.notes).map((note) => `- ${note}`).join('\n'));
    add('before-next', 'Check', source.check);
    articles.push({ slug: source.slug, title: source.title, summary: source.summary, group: source.group.id, panels: source.panels, blocks });
  }

  const meta = { name: entity.entity_name, origin: entity.origin, support_email: entity.support_email };
  for (const [key, value] of Object.entries(meta)) if (!value) throw new Error(`sync-help-source: entity.json has no value for ${key}`);
  const kept = new Map(articles.map((article) => [article.slug, new Set(article.blocks.map((block) => block.id))]));
  for (const article of articles) {
    article.title = applyName(article.title, meta.name);
    article.summary = applyName(article.summary, meta.name);
    for (const block of article.blocks) {
      block.heading = applyName(block.heading, meta.name);
      block.md = applyName(rewriteLinks(block.md, { kept, origin: meta.origin }), meta.name);
    }
  }

  const headings = surfaceHeadings();
  const panels = parseDoc(panelDoc, headings);
  const surfaces = {};
  for (const [heading, key] of Object.entries(headings)) {
    const named = articles.filter((article) => article.panels.some((panel) => sameHeading(panel, heading))).map((article) => article.slug);
    const declared = SURFACE_ARTICLES[key];
    if (named.length && declared) throw new Error(`sync-help-source: '${key}' is named by ${named.join(', ')} and also declared in SURFACE_ARTICLES — keep one`);
    if (!named.length && !declared) throw new Error(`sync-help-source: info-panel surface '${key}' has no guide article — name it in an article's panels, or declare it in SURFACE_ARTICLES (an empty list if the guide has nothing on it)`);
    const slugs = named.length ? named : declared;
    for (const slug of slugs) if (!kept.has(slug)) throw new Error(`sync-help-source: '${key}' points at guide article '${slug}', which is not in the app's help`);
    surfaces[key] = { title: panels[key].title, panel: panels[key].markdown, articles: slugs };
  }
  for (const key of Object.keys(SURFACE_ARTICLES)) {
    if (!Object.values(headings).includes(key)) throw new Error(`sync-help-source: SURFACE_ARTICLES names '${key}', which is not an info-panel surface`);
  }
  for (const article of articles) delete article.panels;

  const groups = guideGroups
    .map((group) => ({ id: group.id, title: group.title, slugs: group.slugs.filter((slug) => kept.has(slug)) }))
    .filter((group) => group.slugs.length);
  const sortedSurfaces = Object.fromEntries(Object.keys(surfaces).sort().map((key) => [key, surfaces[key]]));
  const content = { meta, omitted: counts, groups, articles, surfaces: sortedSurfaces };
  const sha256 = createHash('sha256').update(JSON.stringify(content)).digest('hex');
  return {
    _generated: 'by vori-web/scripts/sync-help-source.mjs from vori-site/src/content/guide.mjs; do not edit',
    sha256,
    ...content,
  };
}

export const serialise = (help) => `${JSON.stringify(help, null, 2)}\n`;

async function main() {
  const help = buildHelp(await loadSource());
  const content = serialise(help);
  const check = process.argv.includes('--check');
  const quiet = process.argv.includes('--quiet');
  const metaContent = `${JSON.stringify(help.meta, null, 2)}\n`;
  // --check builds and validates everything in memory (buildHelp throws on an
  // unresolved surface or a broken source) and writes nothing: the outputs are
  // generated, gitignored artefacts, so there is no committed copy to drift.
  if (check) { console.log('sync-help-source: generator runs cleanly'); return; }
  for (const target of OUTPUTS) {
    mkdirSync(path.dirname(target), { recursive: true });
    writeFileSync(target, content);
  }
  writeFileSync(META_OUTPUT, metaContent);
  if (quiet) return;
  console.log(`sync-help-source: wrote ${OUTPUTS.map((t) => path.relative(REPO, t)).join(' and ')}`);
  console.log(`\nKept — read this before a release (omitted: ${help.omitted.planned} planned, ${help.omitted['site-only']} site-only):`);
  for (const article of help.articles) console.log(`  ${article.slug}: ${article.blocks.map((block) => block.id).join(', ')}`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await main();
