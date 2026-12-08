/**
 * `availableReferences`, tested as the pure function it is — every group
 * it can offer, and the two cases it must never offer a group for: the
 * step being edited itself, and `{{loop.item}}` outside a loop.
 */
import { describe, expect, test } from 'vitest';
import { availableReferences } from './referenceScope';
import { BRANCH, LOOP, SEQUENCE } from './sampleGraphs';

function exprs(groups: ReturnType<typeof availableReferences>): string[] {
  return groups.flatMap((g) => g.items.map((i) => i.expr));
}

describe('availableReferences', () => {
  test('offers every other step, not the one being edited', () => {
    const refs = exprs(availableReferences(SEQUENCE, 'summarise'));
    expect(refs).toContain('{{steps.gather.text}}');
    expect(refs).toContain('{{steps.gather.json}}');
    expect(refs).not.toContain('{{steps.summarise.text}}');
  });

  test('offers the run fields unconditionally', () => {
    const refs = exprs(availableReferences(SEQUENCE, 'gather'));
    expect(refs).toContain('{{run.id}}');
    expect(refs).toContain('{{run.workflow}}');
  });

  test('offers loop.item only for a step inside a loop body', () => {
    const inside = exprs(availableReferences(LOOP, 'scan'));
    const outside = exprs(availableReferences(LOOP, 'list-repos'));
    expect(inside).toContain('{{loop.item}}');
    expect(outside).not.toContain('{{loop.item}}');
  });

  test('offers a step nested in a loop body to a sibling outside it', () => {
    const refs = exprs(availableReferences(LOOP, 'wrap-up'));
    expect(refs).toContain('{{steps.note-it.text}}');
  });

  test('offers nothing for an empty definition beyond run fields', () => {
    const groups = availableReferences({ steps: [] }, null);
    expect(groups).toHaveLength(1);
    expect(groups[0].title).toBe('run');
  });

  test('branch cases do not change which steps are offered', () => {
    const refs = exprs(availableReferences(BRANCH, 'how-bad'));
    expect(refs).toContain('{{steps.look.json}}');
  });
});
