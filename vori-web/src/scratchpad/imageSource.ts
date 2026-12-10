/**
 * Where an image's pixels come from, shared by the inline layouts and the
 * full-screen zoom view.
 *
 * A desktop browser tab on this machine fetches the original from
 * `GET /scratch-img/<id>`. The phone, a desktop browser pointed at some other
 * machine, and the Tauri app window (origin tauri://localhost) cannot reach it, so they ask the query channel
 * (`scratch.image`): the inline layouts take the downscaled `fit` copy (~100–300
 * KB), and the zoom view upgrades to `full` — the original — only once the
 * person actually zooms in and only when the original is bigger than the copy.
 */

import { useEffect, useState } from 'react';
import { connection } from '../connection/connection';
import { withKey } from '../connection/launchKey';
import { isRemoteClient } from '../remote/connect';
import { useView } from '../store/view';

export interface Img {
  id: string;
  w: number;
  h: number;
  caption?: string;
  label?: string;
  /** images sharing a key (grid layout) are one group, shown together */
  group?: string;
}

export type Variant = 'fit' | 'full';

/** Long edge of the `fit` copy (vori/scratch_images.py FIT_LONG_EDGE). An image
 *  no bigger than this gains nothing from asking for the original. */
export const FIT_LONG_EDGE = 1280;

/** Inside the Tauri shell the page origin is tauri://localhost, so a relative
 *  `/scratch-img/<id>` never reaches the session server (and the shell's CSP
 *  allows only `'self'` and `data:` images). Same test as defaultServerUrl. */
const inTauriOrigin = () =>
  location.protocol.startsWith('tauri') || location.hostname === 'tauri.localhost';

export const viaQuery = () =>
  isRemoteClient() || !!useView.getState().activeMachine || inTauriOrigin();

// Keep the last dozen fit copies so flipping between a grid and its
// full-screen view does not cross the relay twice; originals are heavy, so
// only the last two are held.
const CACHE_MAX: Record<Variant, number> = { fit: 12, full: 2 };
const cache: Record<Variant, Map<string, string>> = { fit: new Map(), full: new Map() };
const inflight: Record<Variant, Map<string, Promise<string>>> = { fit: new Map(), full: new Map() };

function fetchViaQuery(id: string, variant: Variant): Promise<string> {
  const hit = cache[variant].get(id);
  if (hit) return Promise.resolve(hit);
  let p = inflight[variant].get(id);
  if (!p) {
    p = connection
      .query<{ mime: string; data: string }>('scratch.image', { id, variant })
      .then((r) => {
        const url = `data:${r.mime};base64,${r.data}`;
        const c = cache[variant];
        c.set(id, url);
        if (c.size > CACHE_MAX[variant]) c.delete(c.keys().next().value as string);
        return url;
      })
      .finally(() => inflight[variant].delete(id));
    inflight[variant].set(id, p);
  }
  return p;
}

/** `src` for one stored image; `failed` once the phone path gave up. With
 *  `enabled` false nothing is fetched and the state is left as it was. */
export function useImageSrc(id: string, variant: Variant = 'fit', enabled = true): { src: string | null; failed: boolean } {
  const remote = viaQuery();
  const [state, setState] = useState<{ src: string | null; failed: boolean }>(
    () => (remote ? { src: cache[variant].get(id) ?? null, failed: false } : { src: withKey(`/scratch-img/${id}`), failed: false }),
  );
  useEffect(() => {
    if (!enabled) return;
    if (!remote) {
      setState({ src: withKey(`/scratch-img/${id}`), failed: false });
      return;
    }
    let live = true;
    setState({ src: cache[variant].get(id) ?? null, failed: false });
    fetchViaQuery(id, variant).then(
      (src) => live && setState({ src, failed: false }),
      () => live && setState({ src: null, failed: true }),
    );
    return () => { live = false; };
  }, [id, remote, variant, enabled]);
  return state;
}
