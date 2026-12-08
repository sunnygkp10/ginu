import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { ConfirmDialog } from './ConfirmDialog';

const setup = (props: Partial<React.ComponentProps<typeof ConfirmDialog>> = {}) => {
  const onClose = vi.fn(); const onConfirm = vi.fn();
  render(<ConfirmDialog open onClose={onClose} onConfirm={onConfirm} title="Sure?" confirmLabel="Do it" {...props}><p>body</p></ConfirmDialog>);
  return { onClose, onConfirm };
};

describe('ConfirmDialog', () => {
  test('is a small dialog with title, body, Cancel and the confirm button', () => {
    setup();
    expect(screen.getByRole('dialog').className).toContain('max-w-[400px]');
    expect(screen.getByRole('heading', { name: 'Sure?' })).toBeTruthy();
    expect(screen.getByText('body')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy();
  });

  test('confirm and cancel call their handlers', () => {
    const { onClose, onConfirm } = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Do it' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test('confirmDisabled blocks the confirm click', () => {
    const { onConfirm } = setup({ confirmDisabled: true });
    fireEvent.click(screen.getByRole('button', { name: 'Do it' }));
    expect(onConfirm).not.toHaveBeenCalled();
  });

  test('pending spins the confirm, disables Cancel and refuses to close', () => {
    const { onClose } = setup({ pending: true });
    expect(screen.getByRole('button', { name: 'Do it' }).getAttribute('aria-busy')).toBe('true');
    expect((screen.getByRole('button', { name: 'Cancel' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('dialog').parentElement!);
    expect(onClose).not.toHaveBeenCalled();
  });

  test('asForm: Enter (submit) confirms through the submit button', () => {
    const { onConfirm } = setup({ asForm: true });
    expect((screen.getByRole('button', { name: 'Do it' }) as HTMLButtonElement).type).toBe('submit');
    fireEvent.submit(screen.getByText('body').closest('form')!);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });
});
