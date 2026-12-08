import { fireEvent, render, screen, act } from '@testing-library/react';
import { beforeAll, describe, expect, test, vi } from 'vitest';
import { installDispatcher } from '../keys/dispatch';
import { DisconnectConfirm } from './DisconnectConfirm';

beforeAll(() => { installDispatcher(); });

const setup = (onConfirm: () => unknown = vi.fn(), onClose = vi.fn()) => {
  render(<DisconnectConfirm open onClose={onClose} onConfirm={onConfirm} />);
  return { onConfirm, onClose };
};
const confirmBtn = () => screen.getByRole('button', { name: 'Disconnect' }) as HTMLButtonElement;
const field = () => screen.getByRole('textbox') as HTMLInputElement;

describe('DisconnectConfirm', () => {
  test('asks, names the consequence, and starts disabled', () => {
    setup();
    expect(screen.getByText('Disconnect the remote session?')).toBeTruthy();
    expect(screen.getByText(/QR code at your computer/)).toBeTruthy();
    expect(confirmBtn().disabled).toBe(true);
  });

  test('stays disabled until the field equals confirm (trimmed, any case)', () => {
    const { onConfirm } = setup();
    fireEvent.change(field(), { target: { value: 'confir' } });
    expect(confirmBtn().disabled).toBe(true);
    fireEvent.click(confirmBtn());
    expect(onConfirm).not.toHaveBeenCalled();
    fireEvent.change(field(), { target: { value: '  CoNfIrM ' } });
    expect(confirmBtn().disabled).toBe(false);
  });

  test('typed confirm disconnects', () => {
    const { onConfirm } = setup();
    fireEvent.change(field(), { target: { value: 'confirm' } });
    fireEvent.click(confirmBtn());
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  test('Submitting the form (Enter) confirms only once it matches', () => {
    const { onConfirm } = setup();
    fireEvent.submit(field().closest('form')!);
    expect(onConfirm).not.toHaveBeenCalled();
    fireEvent.change(field(), { target: { value: 'confirm' } });
    fireEvent.submit(field().closest('form')!);
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  test('Cancel, Escape and the backdrop close without disconnecting', () => {
    const { onConfirm, onClose } = setup();
    fireEvent.change(field(), { target: { value: 'confirm' } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.keyDown(document.body, { key: 'Escape', code: 'Escape' });
    fireEvent.click(screen.getByRole('dialog').parentElement!);
    expect(onClose).toHaveBeenCalledTimes(3);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  test('shows a spinner (aria-busy) while the disconnect is in flight, then closes', async () => {
    let finish!: () => void;
    const onConfirm = vi.fn(() => new Promise<void>((r) => { finish = r; }));
    const { onClose } = setup(onConfirm);
    fireEvent.change(field(), { target: { value: 'confirm' } });
    fireEvent.click(confirmBtn());
    expect(confirmBtn().getAttribute('aria-busy')).toBe('true');
    expect(confirmBtn().disabled).toBe(true);
    fireEvent.click(confirmBtn());
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await act(async () => { finish(); });
    expect(onClose).toHaveBeenCalled();
  });

  test('reopening starts with an empty field', () => {
    const { rerender } = render(<DisconnectConfirm open onClose={() => {}} onConfirm={() => {}} />);
    fireEvent.change(field(), { target: { value: 'confirm' } });
    rerender(<DisconnectConfirm open={false} onClose={() => {}} onConfirm={() => {}} />);
    rerender(<DisconnectConfirm open onClose={() => {}} onConfirm={() => {}} />);
    expect(field().value).toBe('');
  });

  test('a rejected disconnect stays open and shows why', async () => {
    const { onClose } = setup(() => Promise.reject(new Error('no remote session is open')));
    fireEvent.change(field(), { target: { value: 'confirm' } });
    fireEvent.click(confirmBtn());
    expect((await screen.findByRole('alert')).textContent).toContain('no remote session is open');
    expect(onClose).not.toHaveBeenCalled();
    expect(confirmBtn().disabled).toBe(false);
  });
});
