import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { EmptyLine, EmptyState } from './EmptyState';

describe('EmptyState', () => {
  test('plain drops the dashed box and its radius; the default keeps them', () => {
    const { rerender, container } = render(<EmptyState heading="Nothing here" />);
    expect((container.firstChild as HTMLElement).className).toMatch(/border-dashed/);
    expect((container.firstChild as HTMLElement).className).toMatch(/rounded-md/);
    rerender(<EmptyState plain heading="Nothing here" />);
    const cls = (container.firstChild as HTMLElement).className;
    expect(cls).not.toMatch(/border/);
    expect(cls).not.toMatch(/rounded/);
  });

  test('renders its message and its say-it hint', () => {
    const { container } = render(
      <EmptyState
        icon={<span data-testid="icon" />}
        message="no agents yet"
        sayItHint="“make an agent that triages alarms”"
      />,
    );
    expect(screen.getByText('no agents yet')).toBeInTheDocument();
    expect(screen.getByTestId('icon')).toBeInTheDocument();
    // the hint sits beside a "say it:" label as two adjacent text nodes
    // (a literal plus an interpolated prop), so the substring check reads
    // the rendered container rather than asking getByText to resolve an
    // ambiguous multi-node match
    expect(container.textContent).toContain('say it: “make an agent that triages alarms”');
  });

  test('prints no say-it line at all when the area has no creation door', () => {
    // Integrations: both its hints used to read “connect Slack,
    // read-only”, and saying it produced nothing — there is no
    // create/edit/delete path for an integration on any door. A hint
    // naming a door nobody built is what stops the honest ones from
    // being believed, so the whole line is absent rather than reworded.
    const { container } = render(
      <EmptyState icon={<span data-testid="icon" />} message="no integrations yet" />,
    );
    expect(screen.getByText('no integrations yet')).toBeInTheDocument();
    expect(container.textContent).not.toContain('say it');
    expect(container.textContent).not.toContain('◉‿◉');
  });
});

describe('EmptyState heading, description and action', () => {
  test('renders heading, description and action; message is an alias for description', () => {
    render(<EmptyState heading="No matches" description="Try another word." action={<button>Clear</button>} />);
    expect(screen.getByText('No matches')).toBeInTheDocument();
    expect(screen.getByText('Try another word.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Clear' })).toBeInTheDocument();
    render(<EmptyState message="via alias" />);
    expect(screen.getByText('via alias')).toBeInTheDocument();
  });
});

describe('EmptyLine', () => {
  test('renders one muted body line', () => {
    render(<EmptyLine>No matches</EmptyLine>);
    expect(screen.getByText('No matches').className).toContain('text-fg-muted');
  });
});
