import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { LoadingLine } from './Loaders';

describe('LoadingLine', () => {
  test('is a status with the ring and its label', () => {
    const { container } = render(<LoadingLine>Checking…</LoadingLine>);
    expect(screen.getByRole('status')).toHaveTextContent('Checking…');
    expect(container.querySelector('.vori-spinner')).not.toBeNull();
  });
  test('defaults to Loading…', () => {
    render(<LoadingLine />);
    expect(screen.getByRole('status')).toHaveTextContent('Loading…');
  });
});
