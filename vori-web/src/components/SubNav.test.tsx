import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { SubNav, SubNavGroup, SubNavHeader, SubNavRow } from './SubNav';

const at = (path: string, ui: React.ReactNode) => render(<MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>);

describe('SubNav', () => {
  it('marks the row whose route matches as the current page', () => {
    at('/work/projects/a', <SubNav label="Work">
      <SubNavRow to="/work/projects/a" label="A" />
      <SubNavRow to="/work/projects/b" label="B" />
    </SubNav>);
    expect(screen.getByRole('link', { name: 'A' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: 'B' })).not.toHaveAttribute('aria-current');
    expect(screen.getByRole('link', { name: 'A' }).className).toContain('vori-selection');
  });

  it('lets `selected` override the route, and a button row take it too', () => {
    at('/x', <SubNav label="n">
      <SubNavRow to="/x" selected={false} label="X" />
      <SubNavRow onClick={() => {}} selected label="Btn" />
    </SubNav>);
    expect(screen.getByRole('link', { name: 'X' })).not.toHaveAttribute('aria-current');
    expect(screen.getByRole('button', { name: 'Btn' })).toHaveAttribute('aria-current', 'true');
  });

  it('indents a depth-1 row and shows the description', () => {
    at('/', <SubNav label="n">
      <SubNavRow onClick={() => {}} label="Top" />
      <SubNavRow onClick={() => {}} depth={1} label="Child" description="Design" />
    </SubNav>);
    expect(screen.getByRole('button', { name: 'Top' }).className).not.toContain('pl-2xl');
    expect(screen.getByRole('button', { name: /Child/ }).className).toContain('pl-2xl');
    expect(screen.getByText('Design')).toBeInTheDocument();
  });

  it('keeps actions outside the link and puts selection on the frame', () => {
    at('/', <SubNav label="n">
      <SubNavRow to="/s" selected label="S" actions={<button type="button">menu</button>} />
    </SubNav>);
    const frame = screen.getByRole('link', { name: 'S' }).parentElement!;
    expect(frame.className).toContain('vori-selection');
    expect(screen.getByRole('link', { name: 'S' })).not.toContainElement(screen.getByRole('button', { name: 'menu' }));
  });

  it('collapses a collapsible group from its chevron', () => {
    at('/', <SubNav label="n">
      <SubNavGroup label="Products" collapsible><SubNavRow onClick={() => {}} label="Inside" /></SubNavGroup>
    </SubNav>);
    expect(screen.getByText('Inside')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Collapse Products' }));
    expect(screen.queryByText('Inside')).toBeNull();
    expect(screen.getByRole('button', { name: 'Expand Products' })).toHaveAttribute('aria-expanded', 'false');
  });

  it('builds its header on PaneHeader', () => {
    at('/', <SubNav label="n" header={<SubNavHeader title="Shells" count={4} />}>x</SubNav>);
    expect(screen.getByText('Shells').parentElement!.className).toContain('vori-pane-header');
  });
});
