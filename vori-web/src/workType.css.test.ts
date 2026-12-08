import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

// Work (Products, Projects) once re-declared the type ramp at 16/18/24/36px so its
// pages read larger than the rest of the app. One role is one size everywhere:
// no selector other than the documented `.doc-prose` scope may redefine a --fs-* role.
const css = readFileSync(resolve(__dirname, 'index.css'), 'utf8');

describe('type ramp', () => {
  it('Work does not re-declare the type roles', () => {
    expect(css).not.toMatch(/\.work-design\s*\{[^}]*--fs-/);
    expect(css).not.toMatch(/\.work-design[^{]*\{[^}]*\d+px \* var\(--type-scale\)/);
  });
  it('only :root, .doc-prose and .vori-pad-zoom declare --fs-body', () => {
    const owners = [...css.matchAll(/([^{}]+)\{[^{}]*--fs-body\s*:/g)].map((m) => m[1].trim().split('\n').pop()!.trim());
    for (const o of owners) expect([':root', '.doc-prose', '.vori-pad-zoom', 'html']).toContain(o);
  });
});
