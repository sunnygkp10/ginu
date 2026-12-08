import { beforeAll, expect, test, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { useState } from 'react';
import { renderWithProviders as render } from '../testUtils';
import { installDispatcher } from '../keys/dispatch';
import { Dropdown } from './Dropdown';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
beforeAll(() => { installDispatcher(); });

const OPTIONS = [
  { value: '', label: 'All products' },
  { value: 'none', label: 'Standalone' },
  { value: 'relay', label: 'Relay' },
  { value: 'ledger', label: 'Ledger' },
];

function Harness({ initial = '', onChange }: { initial?: string; onChange?: (v: string) => void }) {
  const [v, setV] = useState(initial);
  return <Dropdown aria-label="Product" options={OPTIONS} value={v} onChange={(x) => { setV(x); onChange?.(x); }} />;
}
const trigger = () => screen.getByRole('combobox', { name: 'Product' });
const key = (k: string) => fireEvent.keyDown(trigger(), { key: k, code: k.length === 1 ? `Key${k.toUpperCase()}` : k });

test('trigger shows the current label and is a closed combobox over a listbox', () => {
  render(<Harness initial="relay" />);
  expect(trigger()).toHaveTextContent('Relay');
  expect(trigger()).toHaveAttribute('aria-haspopup', 'listbox');
  expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
});

test('opening exposes listbox and option roles, with the chosen row aria-selected', () => {
  render(<Harness initial="relay" />);
  fireEvent.click(trigger());
  expect(trigger()).toHaveAttribute('aria-expanded', 'true');
  expect(screen.getByRole('listbox', { name: 'Product' })).toBeInTheDocument();
  const options = screen.getAllByRole('option');
  expect(options.map((o) => o.textContent)).toEqual(['All products', 'Standalone', 'Relay', 'Ledger']);
  expect(options.map((o) => o.getAttribute('aria-selected'))).toEqual(['false', 'false', 'true', 'false']);
  expect(options[2].querySelector('svg')).not.toBeNull();      // the check mark
  expect(options[0].querySelector('svg')).toBeNull();
  expect(trigger()).toHaveAttribute('aria-controls', screen.getByRole('listbox').id);
  expect(trigger()).toHaveAttribute('aria-activedescendant', options[2].id);
});

test('clicking an option selects it, closes the list and keeps focus on the trigger', () => {
  const onChange = vi.fn();
  render(<Harness onChange={onChange} />);
  trigger().focus();
  fireEvent.click(trigger());
  fireEvent.click(screen.getByRole('option', { name: 'Ledger' }));
  expect(onChange).toHaveBeenCalledWith('ledger');
  expect(trigger()).toHaveTextContent('Ledger');
  expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  expect(trigger()).toHaveFocus();
});

test('arrow keys move the highlight, Home/End jump, Enter chooses', () => {
  const onChange = vi.fn();
  render(<Harness onChange={onChange} />);
  trigger().focus();
  key('ArrowDown');                                   // opens on the chosen row
  expect(trigger()).toHaveAttribute('aria-expanded', 'true');
  const opts = () => screen.getAllByRole('option');
  expect(trigger()).toHaveAttribute('aria-activedescendant', opts()[0].id);
  key('ArrowDown'); key('ArrowDown');
  expect(trigger()).toHaveAttribute('aria-activedescendant', opts()[2].id);
  key('End');
  expect(trigger()).toHaveAttribute('aria-activedescendant', opts()[3].id);
  key('ArrowDown');                                   // clamped, no wrap
  expect(trigger()).toHaveAttribute('aria-activedescendant', opts()[3].id);
  key('Home');
  expect(trigger()).toHaveAttribute('aria-activedescendant', opts()[0].id);
  key('ArrowDown'); key('Enter');
  expect(onChange).toHaveBeenCalledWith('none');
  expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  expect(trigger()).toHaveFocus();
});

test('type-ahead moves to the next label that starts with the key', () => {
  const onChange = vi.fn();
  render(<Harness onChange={onChange} />);
  trigger().focus();
  key('ArrowDown');
  key('r');
  expect(trigger()).toHaveAttribute('aria-activedescendant', screen.getByRole('option', { name: 'Relay' }).id);
  key('Enter');
  expect(onChange).toHaveBeenCalledWith('relay');
});

test('Escape closes only the list, returns focus, and changes nothing', () => {
  const onChange = vi.fn();
  render(<Harness initial="relay" onChange={onChange} />);
  trigger().focus();
  fireEvent.click(trigger());
  key('ArrowDown');
  key('Escape');
  expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  expect(trigger()).toHaveAttribute('aria-expanded', 'false');
  expect(trigger()).toHaveFocus();
  expect(onChange).not.toHaveBeenCalled();
  expect(trigger()).toHaveTextContent('Relay');
});

test('a labelled dropdown is named by its visible label', () => {
  render(<Dropdown label="Product" options={OPTIONS} value="" onChange={() => {}} />);
  expect(screen.getByRole('combobox', { name: 'Product' })).toHaveTextContent('All products');
});

test('the list is portalled to the body, so a transformed dialog ancestor cannot offset it', () => {
  render(<div style={{ transform: 'translate(10px, 10px)' }}><Harness /></div>);
  fireEvent.click(trigger());
  const box = screen.getByRole('listbox').parentElement!;
  expect(box.parentElement).toBe(document.body);
});

test('inside a Work type scope the list is portalled into that scope, so it reads at the control\'s size', () => {
  render(<div className="work-design" data-testid="scope"><Harness /></div>);
  fireEvent.click(trigger());
  expect(screen.getByTestId('scope')).toContainElement(screen.getByRole('listbox'));
});
