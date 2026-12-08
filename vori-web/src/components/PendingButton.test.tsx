import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { Button } from './Button';

describe('pending buttons', () => {
  test('keeps its label and node while callback work is pending', () => {
    const { rerender } = render(<Button>Save</Button>);
    const button = screen.getByRole('button', { name: 'Save' });
    rerender(<Button pending>Saving…</Button>);
    expect(screen.getByRole('button', { name: 'Save' })).toBe(button);
    expect(button).toHaveAttribute('aria-busy', 'true');
    expect(button).toBeDisabled();
    expect(button.querySelector('.vori-button-spinner')).toBeInTheDocument();
    rerender(<Button>Save</Button>);
    expect(button).toBeEnabled();
    expect(button).not.toHaveAttribute('aria-busy');
  });

  test.each(['resolve', 'reject'] as const)('locks promise work until %s and then allows retry', async (outcome) => {
    let finish!: () => void;
    const work = new Promise<void>((resolve, reject) => { finish = outcome === 'resolve' ? resolve : () => reject(new Error('refused')); });
    const click = vi.fn(() => work);
    render(<Button onClick={click}>Run</Button>);
    const button = screen.getByRole('button', { name: 'Run' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(click).toHaveBeenCalledTimes(1);
    expect(button).toHaveAttribute('aria-busy', 'true');
    await act(async () => { finish(); await work.catch(() => {}); });
    expect(button).toBeEnabled();
  });

  test('ordinary disabled controls never claim to be working', () => {
    render(<Button disabled>Unavailable</Button>);
    expect(screen.getByRole('button')).not.toHaveAttribute('aria-busy');
  });
});
