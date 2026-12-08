/**
 * What's-new tours, from the CHANGELOG (guided-tours design §5, decision 5).
 *
 * `whats-new.generated.json` is written by scripts/whats_new.py from the
 * tagged Added/Changed bullets of every released version, and checked for
 * staleness like vori-types. A step's words are the release's own bullet;
 * its target is the tag.
 * "New" for the user is every version after the one the user last saw a what's-new
 * at, up to the build they are running — newest first, capped at eight
 * steps, with a pointer to Settings → Updates for whatever the cap left out.
 */

import data from './whats-new.generated.json';
import type { Step, StepTarget, Tour } from './types';

/** Release notes carry `<!-- tour: x -->` tags, metadata for the tours
 *  (scripts/whats_new.py reads them from the CHANGELOG, so display text can
 *  lose them). Strip before any markdown render; the manifest already
 *  published for 0.3.3 contains them. */
export function stripHtmlComments(text: string): string {
  return text.replace(/<!--[\s\S]*?-->/g, '').replace(/[ \t]+$/gm, '');
}

export const WHATS_NEW_CAP = 8;

interface GenStep { text: string; target: StepTarget; category: string }
interface GenVersion { version: string; date: string | null; steps: GenStep[] }

const VERSIONS = (data as { versions: GenVersion[] }).versions;

/** SemVer precedence for the shapes we ship: core numerically, then a
 *  release above its own pre-releases. Build metadata is ignored. */
export function compareVersions(a: string, b: string): number {
  const parse = (v: string) => {
    const [core, pre] = v.split('+')[0].split('-', 2) as [string, string | undefined];
    return { nums: core.split('.').map((n) => Number(n) || 0), pre };
  };
  const x = parse(a), y = parse(b);
  for (let i = 0; i < 3; i++) {
    const d = (x.nums[i] ?? 0) - (y.nums[i] ?? 0);
    if (d) return d;
  }
  if (x.pre === y.pre) return 0;
  if (x.pre === undefined) return 1;
  if (y.pre === undefined) return -1;
  return x.pre < y.pre ? -1 : 1;
}

export function whatsNewTour(
  ctx: { seen?: string; current?: string },
  versions: GenVersion[] = VERSIONS,
): Tour {
  const fresh = versions
    .filter((v) => !ctx.seen || compareVersions(v.version, ctx.seen) > 0)
    .filter((v) => !ctx.current || compareVersions(v.version, ctx.current) <= 0)
    .sort((a, b) => compareVersions(b.version, a.version));
  const all: Step[] = fresh.flatMap((v) => v.steps.map((s, i): Step => ({
    id: `${v.version}-${i}`,
    target: s.target,
    copy: { from: 'changelog', text: s.text },
  })));
  const steps = all.slice(0, WHATS_NEW_CAP);
  const newest = fresh[0]?.version;
  return {
    id: 'whats-new',
    kind: 'whats-new',
    title: newest ? `New in ${newest}` : 'What’s new',
    steps,
    more: all.length > steps.length
      ? { label: 'Older changes are in Settings → Updates', route: '/settings/updates' }
      : undefined,
  };
}
