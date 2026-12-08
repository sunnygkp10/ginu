import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PageHeader } from './PageHeader';
import { Page } from './Page';

vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => true }));

const at = (ui: React.ReactElement, path = '/settings/shortcuts') =>
  render(<MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>);

describe('PageHeader', () => {
  it('names the page once: the breadcrumb is the title when no title is passed', () => {
    at(<PageHeader description="Defaults for this computer." info={<i data-testid="info" />} actions={<button>Reset</button>} />);
    expect(screen.getByText('shortcuts')).toBeTruthy();
    expect(screen.queryByRole('heading', { level: 1 })).toBeNull();
    expect(screen.getByText('Defaults for this computer.').tagName).toBe('P');
    expect(screen.getByTestId('info')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Reset' })).toBeTruthy();
  });

  it('a passed title is the h1 and the breadcrumb is not drawn beside it', () => {
    at(<PageHeader>Products</PageHeader>, '/work');
    expect(screen.getByRole('heading', { level: 1, name: 'Products' })).toBeTruthy();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('Page renders it first when given a header', () => {
    at(<Page data-testid="p" header={{ description: 'one line' }}>body</Page>);
    const kids = Array.from(screen.getByTestId('p').children);
    expect(kids[0].tagName).toBe('HEADER');
    expect(kids[0].textContent).toContain('one line');
  });
});
