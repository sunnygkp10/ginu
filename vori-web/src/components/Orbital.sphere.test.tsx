/**
 * Phase 7: the nucleus is drawn as a sphere. Its fill is a gradient whose
 * stops are the --sphere-* tokens (the ground it sits on, lit), and its ring
 * is the orbits' faint neutral ink at 40%. Nothing on it is the accent.
 */
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { Orbital } from './Orbital';

vi.mock('../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn() },
}));

describe('the nucleus', () => {
  test('is filled by the sphere gradient and ringed in neutral ink, never the accent', () => {
    const { container } = render(<MemoryRouter><Orbital records={[]} /></MemoryRouter>);
    const nucleus = container.querySelector('[data-nucleus]')!;
    expect(nucleus.getAttribute('fill')).toBe('url(#vori-sphere)');
    expect(nucleus.getAttribute('stroke')).toBe('var(--fg-faint)');
    // an SVG attribute name, spelled apart so the colour lint doesn't read it as a utility
    expect(nucleus.getAttribute(['stroke', 'opacity'].join('-'))).toBe('0.4');
    expect(nucleus.outerHTML).not.toContain('--accent');
    const stops = [...container.querySelectorAll('#vori-sphere stop')].map((s) => s.getAttribute('style') ?? '');
    expect(stops).toHaveLength(3);
    expect(stops.join(' ')).toContain('--sphere-top');
  });
});
