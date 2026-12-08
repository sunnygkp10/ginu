/**
 * The pure halves of the avatar fallback chain (avatar brief):
 * tolerant parsing of the host's answer, and the client-side downscale's
 * refusal side. `Avatar.test.tsx` covers the candidate ordering and the
 * on-screen fallback walk, which need the component mounted.
 */
import { describe, expect, test } from 'vitest';
import { asAvatarPrefs, downscaleToSquareJpeg } from './avatar';

describe('asAvatarPrefs', () => {
  test('a full report parses through', () => {
    expect(asAvatarPrefs({ choice: 'preset', preset_id: 'fox', photo: null }))
      .toEqual({ choice: 'preset', presetId: 'fox', photo: null });
  });

  test('a custom photo carries its data URL', () => {
    expect(asAvatarPrefs({ choice: 'custom', preset_id: null, photo: 'data:image/jpeg;base64,abc' }))
      .toEqual({ choice: 'custom', presetId: null, photo: 'data:image/jpeg;base64,abc' });
  });

  test.each([
    ['no answer at all', undefined],
    ['a string where a report belongs', 'nope'],
  ])('%s reads as nothing chosen rather than crashing', (_name, payload) => {
    expect(asAvatarPrefs(payload)).toEqual({ choice: null, presetId: null, photo: null });
  });

  test('an unknown choice is dropped, independently of a preset id riding along', () => {
    expect(asAvatarPrefs({ choice: 'uploaded', preset_id: 'fox' }))
      .toEqual({ choice: null, presetId: 'fox', photo: null });
  });

  test.each([
    ['a preset id that is not a string', { choice: 'preset', preset_id: 3 }],
    ['an empty preset id', { choice: 'preset', preset_id: '' }],
  ])('%s parses as no preset id, without crashing', (_name, payload) => {
    expect(asAvatarPrefs(payload)).toEqual({ choice: 'preset', presetId: null, photo: null });
  });
});

describe('downscaleToSquareJpeg', () => {
  test('rejects a non-image file before ever reading its bytes', async () => {
    const file = new File(['hello'], 'notes.txt', { type: 'text/plain' });
    await expect(downscaleToSquareJpeg(file)).rejects.toThrow();
  });
});
