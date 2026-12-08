/**
 * The five presets shipped with vori (avatar brief) —
 * any user may choose one, not only a person signed in through Apple.
 * `vori/avatar.py`'s `PRESET_IDS` is the other half of this list; an id
 * unknown to either side is refused rather than rendered as something it
 * is not, so the two are kept in step by hand.
 *
 * The actual pixels are literals in `themes/avatarPresets.ts`, not here —
 * `src/themes/` is the one place colour literals live (lint-colors.mjs),
 * and a preset is rendered as an external image resource that never sees
 * the host page's `:root` custom properties in the first place.
 */

import { AVATAR_PRESET_DATA_URLS, AVATAR_PRESET_IDS } from '../themes/avatarPresets';

export const PRESET_IDS: string[] = AVATAR_PRESET_IDS;
export const DEFAULT_PRESET_ID: string = PRESET_IDS[0];

export function isPresetId(id: string | null | undefined): id is string {
  return !!id && PRESET_IDS.includes(id);
}

/** An unknown or missing id renders as the default rather than nothing —
 *  the one candidate in `useAvatarCandidates`'s chain that must never fail
 *  to produce an image. */
export function presetDataUrl(id: string | null | undefined): string {
  return (id && AVATAR_PRESET_DATA_URLS[id]) || AVATAR_PRESET_DATA_URLS[DEFAULT_PRESET_ID];
}
