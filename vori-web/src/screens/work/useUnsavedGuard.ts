/** Blocks leaving a page with unsaved edits. The app runs on BrowserRouter
 *  (no data router), so `useBlocker` is not available: in-app links are caught
 *  at the document in the capture phase and the tab close by `beforeunload`.
 *  The browser's own Back button is not caught. */
import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';

export function useUnsavedGuard(dirty: boolean) {
  const navigate = useNavigate();
  const [target, setTarget] = useState<string | null>(null);
  useEffect(() => {
    if (!dirty) return;
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const a = (e.target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null;
      if (!a || a.target === '_blank' || a.origin !== window.location.origin) return;
      e.preventDefault();
      e.stopPropagation();
      setTarget(a.pathname + a.search + a.hash);
    };
    const onUnload = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    document.addEventListener('click', onClick, true);
    window.addEventListener('beforeunload', onUnload);
    return () => { document.removeEventListener('click', onClick, true); window.removeEventListener('beforeunload', onUnload); };
  }, [dirty]);
  /** ask before going somewhere (our own buttons use this too) */
  const guard = useCallback((to: string) => { if (dirty) setTarget(to); else navigate(to); }, [dirty, navigate]);
  return {
    pending: target !== null,
    guard,
    stay: () => setTarget(null),
    leave: () => { const t = target; setTarget(null); if (t) navigate(t); },
  };
}
