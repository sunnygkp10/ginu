/**
 * The circular avatar (avatar brief): provider picture, then
 * the chosen preset or photo, then a default preset — and the fallback
 * fires on image *load failure* too, not only a missing URL, because a
 * Google avatar URL from months ago can 404 today. One `<img>`, walking
 * `useAvatarCandidates`' ordered list on `onError`; the last candidate is
 * always a preset `data:` URL, which cannot 404, so the walk terminates.
 *
 * Used in the nav rail's status dot (`app/nav.tsx`) and the profile
 * header (`screens/settings/Profile.tsx`) — one component, not two, per
 * CLAUDE.md's "extend the existing live-status dot rather than building a
 * parallel one."
 */

import { useEffect, useState } from 'react';
import { useAvatarCandidates } from '../account/avatar';

export function Avatar({ size, className }: { size: number; className?: string }) {
  const candidates = useAvatarCandidates();
  const key = candidates.join('|');
  const [index, setIndex] = useState(0);
  // A different account or a different chosen avatar is a new chain, not a
  // continuation of the old one's failures — start from its first source.
  useEffect(() => { setIndex(0); }, [key]);
  const src = candidates[Math.min(index, candidates.length - 1)];

  return (
    <img
      src={src}
      alt=""
      aria-hidden="true"
      width={size}
      height={size}
      className={className}
      style={{ width: size, height: size, borderRadius: 'var(--radius-pill)', objectFit: 'cover', flexShrink: 0 }}
      onError={() => setIndex((i) => Math.min(i + 1, candidates.length - 1))}
    />
  );
}
