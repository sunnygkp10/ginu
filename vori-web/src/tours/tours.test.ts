import { describe, expect, it } from 'vitest';
import { infoContent } from '../infopanel/content';
import { FIRST_RUN, TOURS } from './definitions';
import { leadOf, resolveStep, resolveTour, SPEAKABLE_WORDS, stripMarkdown, wordCount } from './resolve';
import { SURFACE_ROUTES } from './surfaces';
import type { Tour } from './types';

describe('lead extraction', () => {
  it('takes the first paragraph and strips markdown to spoken words', () => {
    const md = 'Three tabs — **Board**, `Backlog`, [History](x). *Project* filters.\n\n- a bullet\n- another';
    expect(leadOf(md)).toBe('Three tabs — Board, Backlog, History. Project filters.');
  });

  it('stops at the first blank line', () => {
    expect(leadOf('What it is.\n\nHow to use it, at length.')).toBe('What it is.');
  });

  it('never folds a bullet list under the lead into it', () => {
    expect(leadOf('Two tabs shape it.\n- **Voice** one\n- two')).toBe('Two tabs shape it.');
  });

  it('keeps underscores inside words', () => {
    expect(stripMarkdown('the snake_case name')).toBe('the snake_case name');
  });
});

describe('the words come from the info panel and nowhere else', () => {
  it('a step speaks exactly the lead of its surface', () => {
    const r = resolveStep({ id: 'm', target: { surface: 'memory' }, copy: { from: 'info' } });
    expect('why' in r).toBe(false);
    if ('why' in r) return;
    expect(r.lead).toBe(leadOf(infoContent().memory.markdown));
    expect(r.title).toBe(infoContent().memory.title);
    expect(r.route).toBe('/memory');
    expect(r.info).toBe('memory');
  });

  it('a step with no route is skipped with a reason, never crashes the tour', () => {
    const tour: Tour = {
      id: 't', kind: 'first-run', title: 'T',
      steps: [
        { id: 'a', target: { surface: 'search' }, copy: { from: 'info' } },
        { id: 'b', target: { surface: 'home' }, copy: { from: 'info' } },
      ],
    };
    const r = resolveTour(tour);
    expect(r.steps.map((s) => s.id)).toEqual(['b']);
    expect(r.skipped).toEqual([{ id: 'a', why: 'no route for search' }]);
  });

  it('a phone keeps every surface now — memory and extensions are no longer dropped', () => {
    const desk = resolveTour(FIRST_RUN);
    const phone = resolveTour(FIRST_RUN, { phone: true });
    expect(desk.steps.map((s) => s.id)).toContain('memory');
    expect(phone.steps.map((s) => s.id)).toContain('memory');
    expect(phone.steps.map((s) => s.id)).toContain('extensions');
    expect(phone.skipped.map((s) => s.id)).not.toContain('memory');
    expect(phone.skipped.map((s) => s.id)).not.toContain('extensions');
  });

  it('changelog copy is the bullet, stripped', () => {
    const r = resolveStep({
      id: 'x', target: { surface: 'profile' },
      copy: { from: 'changelog', text: 'The **Profile** page shows usage.' },
    });
    if ('why' in r) throw new Error(r.why);
    expect(r.lead).toBe('The Profile page shows usage.');
    expect(r.info).toBe('profile');
  });
});

describe('every shipped tour is valid (the tour lint)', () => {
  for (const tour of Object.values(TOURS)) {
    it(`${tour.id}: every step resolves on desktop, with no step lost`, () => {
      const r = resolveTour(tour);
      expect(r.skipped).toEqual([]);
      expect(r.steps.length).toBe(tour.steps.length);
    });

    it(`${tour.id}: every surface has an info panel and a route`, () => {
      for (const step of tour.steps) {
        if (!('surface' in step.target)) continue;
        expect(infoContent()[step.target.surface], step.id).toBeTruthy();
        expect(SURFACE_ROUTES[step.target.surface] ?? step.route, step.id).toBeTruthy();
      }
    });

    it(`${tour.id}: every lead is speakable (≤ ${SPEAKABLE_WORDS} words)`, () => {
      for (const s of resolveTour(tour).steps) {
        expect(wordCount(s.lead), `${s.id}: "${s.lead}"`).toBeLessThanOrEqual(SPEAKABLE_WORDS);
      }
    });

    it(`${tour.id}: step ids are unique`, () => {
      const ids = tour.steps.map((s) => s.id);
      expect(new Set(ids).size).toBe(ids.length);
    });
  }
});
