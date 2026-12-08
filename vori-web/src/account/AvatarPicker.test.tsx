/**
 * The avatar picker (avatar brief), driven without a backend —
 * same pattern AccountRow.test.tsx uses: the wired registry and the query
 * door set directly. The full upload→downscale→save round trip needs a
 * real image decoder happy-dom does not have, so the picker's own half of
 * that (a non-image file refused before anything is sent) is what is
 * covered here; `avatar.test.ts` covers the downscale function's refusal
 * side in isolation.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { queryClient } from '../connection/query';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';

const query = vi.fn();
const send = vi.fn();

vi.mock('../connection/connection', () => ({
  connection: {
    query: (...args: unknown[]) => query(...args),
    act: (...args: unknown[]) => send(...args),
  },
}));

const { AvatarPicker } = await import('./AvatarPicker');
const { AVATAR_STATUS, AVATAR_SET_PRESET, AVATAR_SET_CUSTOM, AVATAR_CLEAR_CUSTOM } = await import('./avatar');

const ACTS = [AVATAR_SET_PRESET, AVATAR_SET_CUSTOM];

const answers = (prefs: unknown) => { query.mockReset().mockResolvedValue(prefs); };
const serve = (...acts: string[]) =>
  useWiredStore.getState().setFromHello({}, acts, [], undefined, [AVATAR_STATUS]);

beforeEach(() => {
  queryClient.clear();
  send.mockReset();
  useLive.getState().setConn('live');
  serve(...ACTS, AVATAR_CLEAR_CUSTOM);
});

test('five presets render, and the chosen one alone reads as checked', async () => {
  answers({ choice: 'preset', preset_id: 'fox', photo: null });
  render(<AvatarPicker />);

  await screen.findByRole('radio', { name: 'fox preset', checked: true });
  const radios = screen.getAllByRole('radio');
  expect(radios).toHaveLength(5);
  const checked = radios.filter((r) => r.getAttribute('aria-checked') === 'true');
  expect(checked).toHaveLength(1);
});

test('choosing a preset sends its id and nothing else', async () => {
  answers({ choice: null, preset_id: null, photo: null });
  render(<AvatarPicker />);

  fireEvent.click(await screen.findByRole('radio', { name: 'dog preset' }));
  expect(send).toHaveBeenCalledWith(AVATAR_SET_PRESET, { preset_id: 'dog' }, expect.any(Function));
});

test('a refused choice is shown in the host\'s words', async () => {
  answers({ choice: null, preset_id: null, photo: null });
  render(<AvatarPicker />);

  fireEvent.click(await screen.findByRole('radio', { name: 'panda preset' }));
  send.mock.calls[0][2](false, 'Vault is read-only');
  expect(await screen.findByRole('alert')).toHaveTextContent('Vault is read-only');
});

test('remove photo only appears for a custom photo, and clears it on its own door', async () => {
  answers({ choice: 'custom', preset_id: null, photo: 'data:image/jpeg;base64,abc' });
  render(<AvatarPicker />);

  const remove = await screen.findByRole('button', { name: 'Remove photo' });
  fireEvent.click(remove);
  expect(send).toHaveBeenCalledWith(AVATAR_CLEAR_CUSTOM, {}, expect.any(Function));
});

test('a preset choice offers no remove button', async () => {
  answers({ choice: 'preset', preset_id: 'bear', photo: null });
  render(<AvatarPicker />);

  await screen.findByRole('radio', { name: 'bear preset' });
  expect(screen.queryByRole('button', { name: 'Remove photo' })).toBeNull();
});

test('the one-line device-only promise is always on screen', async () => {
  answers({ choice: null, preset_id: null, photo: null });
  render(<AvatarPicker />);
  await waitFor(() => expect(screen.getByText(/stays on this device/)).toBeVisible());
  expect(screen.getByText(/stays on this device/)).toHaveTextContent('never synced or uploaded');
});

test('a non-image file is refused before anything is sent', async () => {
  answers({ choice: null, preset_id: null, photo: null });
  render(<AvatarPicker />);

  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  const file = new File(['hello'], 'notes.txt', { type: 'text/plain' });
  Object.defineProperty(input, 'files', { value: [file] });
  fireEvent.change(input);

  expect(await screen.findByRole('alert')).toHaveTextContent('did not look like an image');
  expect(send).not.toHaveBeenCalled();
});

test('a host that serves neither door disables every control and says so', async () => {
  useWiredStore.getState().setFromHello({}, [], [], undefined, [AVATAR_STATUS]);
  answers({ choice: null, preset_id: null, photo: null });
  render(<AvatarPicker />);

  await waitFor(() => expect(screen.getByRole('radio', { name: 'bear preset' })).toBeDisabled());
  expect(screen.getByRole('button', { name: 'Upload a photo' })).toBeDisabled();
  expect(screen.getByText('This server does not support choosing an avatar.')).toBeVisible();
});
