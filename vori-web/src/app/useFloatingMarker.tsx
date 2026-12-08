import { useRef, useState, useLayoutEffect, useEffect } from 'react';

export function useFloatingMarker(activeKey: string | undefined, deps: unknown[], instant = false) {
  const items = useRef(new Map<string, HTMLElement>());
  const [marker, setMarker] = useState<{ top: number; height: number } | null>(null);
  const [settled, setSettled] = useState(false);
  useLayoutEffect(() => {
    const el = activeKey ? items.current.get(activeKey) : undefined;
    if (!el) { setMarker(null); return; }
    setMarker({ top: el.offsetTop, height: el.offsetHeight });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeKey, ...deps]);
  useEffect(() => {
    if (marker && !settled) {
      const f = requestAnimationFrame(() => setSettled(true));
      return () => cancelAnimationFrame(f);
    }
  }, [marker, settled]);
  const register = (key: string) => (el: HTMLElement | null) => {
    if (el) items.current.set(key, el); else items.current.delete(key);
  };
  const node = marker ? (
    <span
      aria-hidden
      className={`vori-rail-marker${settled && !instant ? ' vori-rail-marker-live' : ''}`}
      style={{ transform: `translateY(${marker.top}px)`, height: marker.height }}
    />
  ) : null;
  return { register, node };
}
