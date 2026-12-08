import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Card } from './Card';

describe('Card', () => {
  it('carries the one surface and passes layout classes through', () => {
    render(<Card data-testid="c" className="grid gap-2xl">body</Card>);
    const el = screen.getByTestId('c');
    for (const c of ['rounded-raised', 'border', 'border-edge', 'bg-raised', 'p-xl', 'grid', 'gap-2xl']) expect(el).toHaveClass(c);
    expect(el).toHaveAttribute('data-sheet', 'raised');
  });

  it('renders a header, actions and footer around the body', () => {
    render(<Card as="section" data-testid="c" header="Title" actions={<button>Act</button>} footer={<button>Save</button>} className="grid">body</Card>);
    expect(screen.getByRole('heading', { name: 'Title' })).toHaveClass('text-subhead', 'font-semibold');
    expect(screen.getByRole('button', { name: 'Act' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();
    expect(screen.getByText('body')).toHaveClass('grid');
    expect(screen.getByTestId('c').tagName).toBe('SECTION');
  });

  it('compact is 12px with the same surface', () => {
    render(<Card data-testid="c" size="compact">body</Card>);
    const el = screen.getByTestId('c');
    for (const c of ['rounded-raised', 'border', 'border-edge', 'bg-raised', 'p-md']) expect(el).toHaveClass(c);
    expect(el).not.toHaveClass('p-xl');
  });
});
