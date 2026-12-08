/**
 * The avatar fallback chain (avatar brief): the provider's own
 * picture first, then whatever preset or custom photo the person chose,
 * then a default preset — and the fallback fires on image *load failure*
 * as well as on a missing URL, because a Google avatar URL from months ago
 * can 404 today. `Avatar.tsx` is where that error handling lives; this file
 * only builds the ordered list of candidates it walks.
 *
 * The photo travels on the `avatar.status` query alone, never on the
 * pushed `avatar` slice (`vori/state/schema.py`'s `AvatarSlice` explains
 * why) — a preset switch or a new photo patches the slice, which
 * `connection/query.ts`'s `avatar.` prefix turns into a refetch of this
 * query, the same two-step `account`'s doors already use.
 */

import { useCallback } from 'react';
import type { ActName, ActParams } from 'vori-types';
import { connection } from '../connection/connection';
import { queryClient, useServerQuery } from '../connection/query';
import { useWired } from '../store/wired';
import { presetDataUrl, isPresetId } from '../avatar/presets';
import { useAccount } from './account';

export const AVATAR_STATUS = 'avatar.status';
export const AVATAR_SET_PRESET = 'avatar.set_preset';
export const AVATAR_SET_CUSTOM = 'avatar.set_custom';
export const AVATAR_CLEAR_CUSTOM = 'avatar.clear_custom';

export interface AvatarPrefs {
  choice: 'preset' | 'custom' | null;
  presetId: string | null;
  /** a `data:image/jpeg;base64,...` URL, only when `choice` is `'custom'` */
  photo: string | null;
}

const EMPTY_PREFS: AvatarPrefs = { choice: null, presetId: null, photo: null };

export function asAvatarPrefs(data: unknown): AvatarPrefs {
  if (!data || typeof data !== 'object') return EMPTY_PREFS;
  const value = data as Record<string, unknown>;
  const choice = value.choice === 'preset' || value.choice === 'custom' ? value.choice : null;
  return {
    choice,
    presetId: typeof value.preset_id === 'string' && value.preset_id ? value.preset_id : null,
    photo: typeof value.photo === 'string' && value.photo ? value.photo : null,
  };
}

export function useAvatarPrefs(): AvatarPrefs {
  const status = useServerQuery<unknown>(AVATAR_STATUS);
  return asAvatarPrefs(status.data);
}

/** §the brief's fallback order: the account's own picture, then this
 *  Mac's chosen preset or photo, then the default preset — always at
 *  least one candidate, so `Avatar.tsx` never runs out of images to try. */
export function useAvatarCandidates(): string[] {
  const { picture } = useAccount();
  const prefs = useAvatarPrefs();
  const list: string[] = [];
  if (picture) list.push(picture);
  if (prefs.choice === 'custom' && prefs.photo) list.push(prefs.photo);
  else if (prefs.choice === 'preset' && isPresetId(prefs.presetId)) list.push(presetDataUrl(prefs.presetId));
  list.push(presetDataUrl(null));
  return list;
}

function send(name: string, params: Record<string, unknown>,
              ack: (ok: boolean, why: string) => void): void {
  connection.act(name as ActName, params as ActParams[ActName], (ok, why) => {
    if (ok) void queryClient.invalidateQueries({ queryKey: [AVATAR_STATUS] });
    ack(ok, why);
  });
}

export function useCanPickAvatar(): boolean {
  // All three ride one `avatar.register` call on the host, so there is no
  // real server that serves one without the others — required together
  // rather than per-button, unlike account.ts's independently-gated doors.
  return useWired({ acts: [AVATAR_SET_PRESET, AVATAR_SET_CUSTOM, AVATAR_CLEAR_CUSTOM] }).wired;
}

export function useSetPreset(): (id: string, ack?: (ok: boolean, why: string) => void) => void {
  return useCallback((id, ack) => {
    send(AVATAR_SET_PRESET, { preset_id: id }, (ok, why) => ack?.(ok, why));
  }, []);
}

export function useSetCustomPhoto(): (dataUrl: string, ack?: (ok: boolean, why: string) => void) => void {
  return useCallback((dataUrl, ack) => {
    send(AVATAR_SET_CUSTOM, { data_url: dataUrl }, (ok, why) => ack?.(ok, why));
  }, []);
}

export function useClearCustomPhoto(): (ack?: (ok: boolean, why: string) => void) => void {
  return useCallback((ack) => {
    send(AVATAR_CLEAR_CUSTOM, {}, (ok, why) => ack?.(ok, why));
  }, []);
}

/** Read a picked file, crop it to a centred square and re-encode it small
 *  (the brief: "a couple of hundred pixels on a side") — entirely in the
 *  browser, before anything is sent anywhere. Rejects non-images; the
 *  caller decides what to say about that. */
export function downscaleToSquareJpeg(file: File, side = 256): Promise<string> {
  return new Promise((resolve, reject) => {
    if (!file.type.startsWith('image/')) { reject(new Error('not an image')); return; }
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('could not read the file'));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error('could not decode the image'));
      img.onload = () => {
        const crop = Math.min(img.naturalWidth, img.naturalHeight);
        const canvas = document.createElement('canvas');
        canvas.width = side;
        canvas.height = side;
        const ctx = canvas.getContext('2d');
        if (!ctx) { reject(new Error('no 2d context')); return; }
        ctx.drawImage(
          img,
          (img.naturalWidth - crop) / 2, (img.naturalHeight - crop) / 2, crop, crop,
          0, 0, side, side,
        );
        resolve(canvas.toDataURL('image/jpeg', 0.85));
      };
      img.src = String(reader.result);
    };
    reader.readAsDataURL(file);
  });
}
