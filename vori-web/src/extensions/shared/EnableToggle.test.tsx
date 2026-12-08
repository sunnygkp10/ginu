import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, test, vi } from 'vitest';
import { EnableToggle } from './EnableToggle';

describe('EnableToggle', () => {
  test('renders a real switch reflecting the enabled prop', () => {
    render(<EnableToggle enabled={true} onToggle={() => {}} label="escalate" />);
    const el = screen.getByRole('switch', { name: 'escalate' });
    expect(el).toHaveAttribute('aria-checked', 'true');
  });

  test('fires onToggle with the flipped value, and never touches a store itself', async () => {
    const onToggle = vi.fn();
    render(<EnableToggle enabled={false} onToggle={onToggle} label="reporter" />);
    await userEvent.click(screen.getByRole('switch', { name: 'reporter' }));
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(onToggle).toHaveBeenCalledWith(true);
  });

  test('a disabled toggle refuses the click', async () => {
    const onToggle = vi.fn();
    render(<EnableToggle enabled={true} onToggle={onToggle} disabled label="mechanical" />);
    await userEvent.click(screen.getByRole('switch', { name: 'mechanical' }));
    expect(onToggle).not.toHaveBeenCalled();
  });
});
