import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { Skeleton, SurfaceSkeleton } from './SurfaceSkeleton';

describe('Skeleton', () => {
  test('announces itself only when given a label', () => {
    const { container } = render(<><Skeleton label="Loading name" /><Skeleton /></>);
    expect(screen.getAllByRole('status')).toHaveLength(1);
    expect(container.querySelectorAll('.vori-skeleton')).toHaveLength(2);
  });
  test('on-raised tone uses the raised-surface fill', () => {
    const { container } = render(<Skeleton tone="on-raised" />);
    expect(container.firstElementChild?.className).toContain('bg-hover-raised');
  });
  test('SurfaceSkeleton is rows of Skeleton', () => {
    const { container } = render(<SurfaceSkeleton label="agents" rows={3} />);
    expect(container.querySelectorAll('.vori-skeleton')).toHaveLength(3);
  });
});
