/**
 * Definition → words. The only place a tour's text is produced, and it
 * produces it by reading: the lead paragraph of the info panel, or the
 * CHANGELOG bullet. Nothing here writes copy.
 */

import { infoContent, type InfoSurface } from '../infopanel/content';
import { SURFACE_ROUTES } from './surfaces';
import type { ResolvedStep, ResolvedTour, Step, Tour } from './types';

/** The most words a spoken lead may run to. 38 of the 39 panels' first
 *  paragraphs were at or under this when it was set (design "Facts"). */
export const SPEAKABLE_WORDS = 45;

/** Markdown reduced to the words a person would say: bold, italics,
 *  inline code and links become their text. */
export function stripMarkdown(md: string): string {
  return md
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/(^|[^*\w])\*([^*\n]+)\*(?!\w)/g, '$1$2')
    .replace(/(^|[^_\w])_([^_\n]+)_(?!\w)/g, '$1$2')
    .replace(/\s+/g, ' ')
    .trim();
}

/** The first paragraph of an info entry — the "what is this" line. A
 *  bullet list directly under it is not part of the lead. */
export function leadOf(markdown: string): string {
  const first = markdown.trim().split(/\n\s*\n/)[0] ?? '';
  const prose = first.split('\n').filter((l) => !/^\s*[-*]\s/.test(l)).join(' ');
  return stripMarkdown(prose);
}

export function wordCount(text: string): number {
  return text.split(/\s+/).filter(Boolean).length;
}

interface ResolveOpts {
  phone?: boolean;
}

function surfaceOf(step: Step): InfoSurface | null {
  return 'surface' in step.target ? step.target.surface : null;
}

export function resolveStep(step: Step, opts: ResolveOpts = {}): ResolvedStep | { why: string } {
  if (opts.phone && step.phone === 'skip') return { why: 'not on a phone' };
  const surface = surfaceOf(step);
  const entry = surface ? infoContent()[surface] : undefined;
  if (surface && !entry) return { why: `no info panel for ${surface}` };

  let route = step.route ?? '';
  if (surface) {
    const place = SURFACE_ROUTES[surface];
    if (!place && !step.route) return { why: `no route for ${surface}` };
    if (place) {
      if (opts.phone && !place.phone && !(step.phone && typeof step.phone === 'object')) {
        return { why: `${surface} is not on a phone` };
      }
      route = step.route ?? place.route;
    }
  }

  let target = surface ?? ('anchor' in step.target ? step.target.anchor : '');
  if (opts.phone && step.phone && typeof step.phone === 'object') target = step.phone.anchor;

  const lead = step.copy.from === 'info'
    ? (entry ? leadOf(entry.markdown) : '')
    : stripMarkdown(step.copy.text);
  if (!lead) return { why: 'no words to say' };

  return {
    id: step.id,
    target,
    route,
    title: entry?.title ?? step.id,
    lead,
    info: entry ? surface : null,
    infoMarkdown: entry?.markdown,
    ask: step.ask ?? 'questions',
  };
}

export function resolveTour(tour: Tour, opts: ResolveOpts = {}): ResolvedTour {
  const steps: ResolvedStep[] = [];
  const skipped: { id: string; why: string }[] = [];
  for (const step of tour.steps) {
    const r = resolveStep(step, opts);
    if ('why' in r) skipped.push({ id: step.id, why: r.why });
    else steps.push(r);
  }
  return { id: tour.id, kind: tour.kind, title: tour.title, steps, more: tour.more, skipped };
}
