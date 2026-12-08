import { expect, test, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SideList } from './SideList';

const items = [
  { key: 'a', label: 'No project', count: 189 },
  { key: 'b', label: 'Relay', count: 3 },
];

test('a plain list shows every row', () => {
  render(<SideList aria-label="Topics" items={items} selected="a" onSelect={() => {}} />);
  expect(screen.getByRole('button', { name: /Relay/ })).toBeTruthy();
});

test('collapsible lists start open', () => {
  render(<SideList aria-label="Folders" collapsible items={items} selected="a" onSelect={() => {}} />);
  expect(screen.getByRole('button', { name: /No project/, expanded: true })).toBeTruthy();
  expect(screen.getByRole('button', { name: /Relay/ })).toBeTruthy();
});

test('defaultFolded starts folded, still shows where you are, and opens on tap', async () => {
  const onSelect = vi.fn();
  render(<SideList aria-label="Folders" collapsible defaultFolded items={items} selected="a" onSelect={onSelect} />);
  const head = screen.getByRole('button', { name: /No project/, expanded: false });
  expect(head.textContent).toContain('189');
  expect(screen.queryByRole('button', { name: /Relay/ })).toBeNull();
  await userEvent.click(head);
  await userEvent.click(screen.getByRole('button', { name: /Relay/ }));
  expect(onSelect).toHaveBeenCalledWith('b');
});

test('framed puts the list in a raised sheet, plain does not', () => {
  const { container, rerender } = render(<SideList aria-label="Topics" framed items={items} selected="a" onSelect={() => {}} />);
  expect(container.querySelector('nav[data-sheet="raised"]')).toBeTruthy();
  rerender(<SideList aria-label="Topics" items={items} selected="a" onSelect={() => {}} />);
  expect(container.querySelector('[data-sheet]')).toBeNull();
});

test('ruled draws the row rules without a card of its own, so a list in a card is not a card in a card', () => {
  const { container } = render(<SideList aria-label="Folders" ruled items={items} selected="a" onSelect={() => {}} />);
  expect(container.querySelector('[data-sheet]')).toBeNull();
  expect(container.querySelector('nav')!.className).toContain('before:bg-line');
});
