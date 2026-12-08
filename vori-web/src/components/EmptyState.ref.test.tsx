import { afterEach, expect, test, vi } from 'vitest';
import { render } from '@testing-library/react';
import { Presence } from './Presence';
import { EmptyLine } from './EmptyState';

afterEach(() => vi.restoreAllMocks());

test('Presence can wrap EmptyLine without a function-component ref warning', () => {
  const err = vi.spyOn(console, 'error').mockImplementation(() => {});
  render(<Presence><EmptyLine>Nothing yet</EmptyLine></Presence>);
  expect(err.mock.calls.filter((c) => String(c.join(' ')).includes('cannot be given refs'))).toEqual([]);
});

test('EmptyLine forwards its ref to the paragraph', () => {
  const ref = { current: null as HTMLParagraphElement | null };
  render(<EmptyLine ref={ref}>x</EmptyLine>);
  expect(ref.current?.tagName).toBe('P');
});
