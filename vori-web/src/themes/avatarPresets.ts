/**
 * The five avatar presets' actual pixels (avatar brief, art
 * replaced): a bear, cat, dog, fox and panda in one "cute AI
 * companion" style — soft flat vector shading, big glossy eyes, head
 * centred and filling most of the frame, on one mid-tone teal-grey ground
 * that reads on both light and dark themes and survives the round crop at
 * 32px. Generated with a GPT image model, then resized to 192px (3x the
 * largest size shown) and encoded as WebP, ~5 KB each.
 *
 * Rendered by `<img>`, which never sees the host page's `:root` custom
 * properties, so the art carries its own ground rather than a theme token.
 *
 * `vori/avatar.py`'s `PRESET_IDS` is the other half of this list; an id
 * unknown to either side is refused rather than rendered as something it
 * is not, so the two are kept in step by hand. An id saved by an earlier
 * version (aurora, ember, moss, slate, tide) is unknown to both and falls
 * back to the default.
 */

import bear from '../assets/avatars/bear.webp';
import cat from '../assets/avatars/cat.webp';
import dog from '../assets/avatars/dog.webp';
import fox from '../assets/avatars/fox.webp';
import panda from '../assets/avatars/panda.webp';

const PRESET_IMAGES: Record<string, string> = { bear, cat, dog, fox, panda };

export const AVATAR_PRESET_IDS: string[] = Object.keys(PRESET_IMAGES);

/** Image URLs, keyed by preset id. (Named for the SVG data URLs these
 *  replaced; callers only need something `<img src>` accepts.) */
export const AVATAR_PRESET_DATA_URLS: Record<string, string> = PRESET_IMAGES;
