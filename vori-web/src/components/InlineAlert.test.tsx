import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { InlineAlert } from './InlineAlert';

describe('InlineAlert', () => {
  it('an error is a live alert; warning and info are polite status', () => {
    const { rerender } = render(<InlineAlert tone="error">Bad key</InlineAlert>);
    expect(screen.getByRole('alert')).toHaveTextContent('Bad key');
    rerender(<InlineAlert tone="warning">Heads up</InlineAlert>);
    expect(screen.getByRole('status')).toHaveTextContent('Heads up');
    rerender(<InlineAlert tone="info">FYI</InlineAlert>);
    expect(screen.getByRole('status')).toHaveTextContent('FYI');
  });

  it('boxed by default, no box when bare; the icon is decorative either way', () => {
    const { rerender, container } = render(<InlineAlert tone="error">x</InlineAlert>);
    expect(screen.getByRole('alert')).toHaveClass('rounded-md', 'border', 'px-lg', 'py-md');
    expect(container.querySelector('svg')?.closest('[aria-hidden="true"]')).toBeTruthy();
    rerender(<InlineAlert tone="error" bare>x</InlineAlert>);
    expect(screen.getByRole('alert')).not.toHaveClass('border');
    expect(container.querySelector('svg')).toBeTruthy();
  });

  it('stacks its action under the message and accepts a custom icon', () => {
    render(<InlineAlert tone="warning" stacked icon={<i data-testid="ic" />} action={<button>Do it</button>}>Careful</InlineAlert>);
    expect(screen.getByTestId('ic')).toBeInTheDocument();
    expect(screen.getByText('Careful').parentElement).toContainElement(screen.getByRole('button', { name: 'Do it' }));
  });

  it('renders its action beside the message', () => {
    render(<InlineAlert tone="error" action={<button>retry</button>}>Could not load</InlineAlert>);
    expect(screen.getByRole('button', { name: 'retry' })).toBeInTheDocument();
  });
});
