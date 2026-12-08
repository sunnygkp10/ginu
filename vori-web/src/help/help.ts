/**
 * The app's help, as the page reads it: `help.generated.json`, generated
 * by `scripts/sync-help-source.mjs` from vori-site's guide. It is gitignored
 * and regenerated automatically (vite dev/build, vitest, `pnpm build`,
 * `pnpm lint`); `pnpm lint` also runs lint-help over it. Never edit the
 * JSON; edit the guide.
 *
 * Bundled, so the page works offline and fetches nothing. Imported only
 * from the lazily loaded help screen, so the main bundle carries none of it.
 */

import data from './help.generated.json';

export interface HelpBlock {
  id: string;
  heading: string;
  md: string;
}

export interface HelpArticle {
  slug: string;
  title: string;
  summary: string;
  group: string;
  blocks: HelpBlock[];
}

export interface HelpGroup {
  id: string;
  title: string;
  slugs: string[];
}

export interface HelpMeta {
  name: string;
  origin: string;
  support_email: string;
}

export const HELP_META: HelpMeta = data.meta;
export const HELP_GROUPS: HelpGroup[] = data.groups;
export const HELP_ARTICLES: HelpArticle[] = data.articles;

export function articleFor(slug: string | undefined): HelpArticle | undefined {
  return slug ? HELP_ARTICLES.find((a) => a.slug === slug) : undefined;
}

const words = (text: string) => text.toLowerCase().match(/[a-z0-9]+/g) ?? [];

/** The filter box (decision 6: a plain filter now, global search later):
 *  an article matches when every typed word appears somewhere in it —
 *  title, summary, or any block. Order stays the guide's. */
export function filterArticles(query: string, articles: HelpArticle[] = HELP_ARTICLES): HelpArticle[] {
  const terms = words(query);
  if (!terms.length) return articles;
  return articles.filter((a) => {
    const hay = [a.title, a.summary, ...a.blocks.flatMap((b) => [b.heading, b.md])].join(' ').toLowerCase();
    return terms.every((t) => hay.includes(t));
  });
}
