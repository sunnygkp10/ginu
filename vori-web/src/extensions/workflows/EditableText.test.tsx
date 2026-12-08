import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { EditableText } from './fields';

const pencil = () => screen.getByRole('button', { name: 'Edit name' });

describe('EditableText read-then-edit', () => {
  test('must read as plain text with no input until the pencil is clicked', () => {
    render(<EditableText label="name" value="Nightly build" onCommit={vi.fn()} />);
    expect(screen.getByText('Nightly build')).toBeTruthy();
    expect(screen.queryByRole('textbox')).toBeNull();
    fireEvent.click(pencil());
    expect((screen.getByRole('textbox', { name: 'name' }) as HTMLInputElement).value).toBe('Nightly build');
  });

  test('must save on Enter and return to plain text', () => {
    const on = vi.fn();
    render(<EditableText label="name" value="a" onCommit={on} />);
    fireEvent.click(pencil());
    const box = screen.getByRole('textbox');
    fireEvent.change(box, { target: { value: 'b' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(on).toHaveBeenCalledExactlyOnceWith('b');
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  test('must save on blur', () => {
    const on = vi.fn();
    render(<EditableText label="name" value="a" onCommit={on} />);
    fireEvent.click(pencil());
    const box = screen.getByRole('textbox');
    fireEvent.change(box, { target: { value: 'c' } });
    fireEvent.blur(box);
    expect(on).toHaveBeenCalledExactlyOnceWith('c');
  });

  test('never saves on Escape, and the old text comes back', () => {
    const on = vi.fn();
    render(<EditableText label="name" value="a" onCommit={on} />);
    fireEvent.click(pencil());
    const box = screen.getByRole('textbox');
    fireEvent.change(box, { target: { value: 'zzz' } });
    fireEvent.keyDown(box, { key: 'Escape' });
    expect(on).not.toHaveBeenCalled();
    expect(screen.getByText('a')).toBeTruthy();
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  test('only commits a change: an untouched edit saves nothing', () => {
    const on = vi.fn();
    render(<EditableText label="name" value="a" onCommit={on} />);
    fireEvent.click(pencil());
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    expect(on).not.toHaveBeenCalled();
  });
});
