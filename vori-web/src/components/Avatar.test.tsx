/**
 * The circular avatar's fallback chain (avatar brief): provider
 * picture, then the chosen preset or photo, then the default preset — and
 * the walk must advance on an `error` event, not only when a source is
 * simply missing, because a stale Google avatar URL 404s rather than
 * coming back empty.
 */
import { fireEvent, render, waitFor } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { ACCOUNT_STATUS } from '../account/account';
import { AVATAR_STATUS } from '../account/avatar';
import { DEFAULT_PRESET_ID, presetDataUrl } from '../avatar/presets';
import { queryClient } from '../connection/query';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';

const mockQuery = vi.fn();

vi.mock('../connection/connection', () => ({
  connection: { query: (...args: unknown[]) => mockQuery(...args) },
}));

const { Avatar } = await import('./Avatar');

const NO_ACCOUNT = { signed_in: false, reachable: true, doors: [] };
const NO_PREFS = { choice: null, preset_id: null, photo: null };

function answer(account: unknown, prefs: unknown) {
  mockQuery.mockReset().mockImplementation((name: string) =>
    Promise.resolve(name === ACCOUNT_STATUS ? account : prefs));
}

/** `alt=""` (a deliberately decorative image, see Avatar.tsx) drops the
 *  `<img>` out of the accessibility tree, so a plain DOM lookup is the
 *  honest query here. The queries resolve asynchronously, so the first
 *  paint is the loading-time fallback — waiting on the expected `src`
 *  itself, not merely the element's presence, is what this actually needs. */
async function expectSrc(container: HTMLElement, src: string): Promise<HTMLImageElement> {
  await waitFor(() => expect(container.querySelector('img')).toHaveAttribute('src', src));
  return container.querySelector('img') as HTMLImageElement;
}

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, [], [], undefined, [ACCOUNT_STATUS, AVATAR_STATUS]);
});

test('the provider picture is tried first', async () => {
  answer({ signed_in: true, reachable: true, doors: [], picture: 'https://example.com/p.jpg' }, NO_PREFS);
  const { container } = render(<Avatar size={24} />);
  await expectSrc(container, 'https://example.com/p.jpg');
});

test('a failed provider picture falls through to the chosen preset', async () => {
  answer(
    { signed_in: true, reachable: true, doors: [], picture: 'https://example.com/dead.jpg' },
    { choice: 'preset', preset_id: 'fox', photo: null },
  );
  const { container } = render(<Avatar size={24} />);
  const img = await expectSrc(container, 'https://example.com/dead.jpg');
  fireEvent.error(img);
  await expectSrc(container, presetDataUrl('fox'));
});

test('a custom photo is tried before the default preset', async () => {
  const photo = 'data:image/jpeg;base64,abc123';
  answer(NO_ACCOUNT, { choice: 'custom', preset_id: null, photo });
  const { container } = render(<Avatar size={24} />);
  await expectSrc(container, photo);
});

test('nothing chosen and no provider picture renders the default preset', async () => {
  answer(NO_ACCOUNT, NO_PREFS);
  const { container } = render(<Avatar size={24} />);
  await expectSrc(container, presetDataUrl(DEFAULT_PRESET_ID));
});

test('a failed custom photo falls all the way through to the default preset', async () => {
  answer(NO_ACCOUNT, { choice: 'custom', preset_id: null, photo: 'data:image/jpeg;base64,corrupt' });
  const { container } = render(<Avatar size={24} />);
  const img = await expectSrc(container, 'data:image/jpeg;base64,corrupt');
  fireEvent.error(img);
  await expectSrc(container, presetDataUrl(DEFAULT_PRESET_ID));
});

test('the default preset itself cannot fail further — the chain stays put', async () => {
  answer(NO_ACCOUNT, NO_PREFS);
  const { container } = render(<Avatar size={24} />);
  const img = await expectSrc(container, presetDataUrl(DEFAULT_PRESET_ID));
  fireEvent.error(img);
  await expectSrc(container, presetDataUrl(DEFAULT_PRESET_ID));
});
