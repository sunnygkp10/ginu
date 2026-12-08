import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { Dropdown } from './Dropdown';
import { InlineField } from './InlineField';
import { TextField } from './Field';

const OPTIONS = [{ value: 'low', label: 'low' }, { value: 'normal', label: 'normal' }, { value: 'high', label: 'high' }];

function Priority({ editable = true, onChange = () => {} }: { editable?: boolean; onChange?: (v: string) => void }) {
  const [v, setV] = useState('normal');
  return (
    <InlineField label="Priority" value={v} editable={editable}
                 editor={({ close }) => (
                   <Dropdown aria-label="priority" value={v} options={OPTIONS}
                             onChange={(n) => { setV(n); onChange(n); close(); }} />
                 )} />
  );
}

describe('InlineField', () => {
  test('reads as plain text: the label and the value, no control', () => {
    render(<Priority />);
    expect(screen.getByText('Priority')).toBeInTheDocument();
    expect(screen.getByText('normal')).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  test('an empty value reads None, or the caller\'s word, never an empty input', () => {
    const { rerender } = render(<InlineField label="Due" value="" editor={() => <TextField aria-label="due" />} />);
    expect(screen.getByText('None')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).toBeNull();
    rerender(<InlineField label="Due" value={null} emptyLabel="Not set" editor={() => <TextField aria-label="due" />} />);
    expect(screen.getByText('Not set')).toBeInTheDocument();
  });

  test('read-only: no edit button, nothing to focus, and clicking the value does nothing', async () => {
    render(<Priority editable={false} />);
    expect(screen.queryByRole('button')).toBeNull();
    await userEvent.click(screen.getByText('normal'));
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  test('clicking the value turns it into its control, focused and open; choosing returns it to text', async () => {
    const onChange = vi.fn();
    render(<Priority onChange={onChange} />);
    await userEvent.click(screen.getByRole('button', { name: 'edit Priority' }));
    const combo = screen.getByRole('combobox', { name: 'priority' });
    expect(combo).toHaveFocus();
    expect(combo).toHaveAttribute('aria-expanded', 'true');
    await userEvent.click(screen.getByRole('option', { name: 'high' }));
    expect(onChange).toHaveBeenCalledWith('high');
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.getByText('high')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'edit Priority' })).toHaveFocus();
  });

  test('Enter on the row opens it; Escape returns to text without changing it and without leaking', async () => {
    const outer = vi.fn();
    render(<div onKeyDown={(e) => { if (e.key === 'Escape') outer(); }}><Priority /></div>);
    screen.getByRole('button', { name: 'edit Priority' }).focus();
    await userEvent.keyboard('{Enter}');
    const combo = screen.getByRole('combobox', { name: 'priority' });
    // one Escape closes the open list and the row together
    fireEvent.keyDown(combo, { key: 'Escape' });
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.getByText('normal')).toBeInTheDocument();
    expect(outer).not.toHaveBeenCalled();
  });

  test('focus leaving the row returns it to text', async () => {
    render(<><Priority /><button>elsewhere</button></>);
    await userEvent.click(screen.getByRole('button', { name: 'edit Priority' }));
    await userEvent.keyboard('{Escape}');
    await userEvent.click(screen.getByRole('button', { name: 'edit Priority' }));
    await userEvent.click(screen.getByRole('button', { name: 'elsewhere' }));
    expect(screen.queryByRole('combobox')).toBeNull();
  });

  test('a row that stops being editable while open falls back to text', async () => {
    const { rerender } = render(<Priority />);
    await userEvent.click(screen.getByRole('button', { name: 'edit Priority' }));
    rerender(<Priority editable={false} />);
    expect(screen.queryByRole('combobox')).toBeNull();
  });
});
