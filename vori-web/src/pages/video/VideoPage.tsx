/**
 * A recorded page whose recording has a scene cut (`scenes: true` on the
 * page component, vori/pages/component.py): fetch the cut and play it as a
 * video. Anything that goes wrong — an older Mac without the route, a phone
 * that only reaches the Mac over the data channel, a document that does
 * not parse — shows `fallback` instead, the page as it always played.
 */

import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { withKey } from '../../connection/launchKey';
import { asSceneDoc } from './sceneDoc';
import type { SceneDoc } from './sceneDoc';
import { VideoPlayer } from './VideoPlayer';

export function sceneUrl(pageId: string, version: number): string {
  return `/page/${pageId}/${version}/scenes`;
}

export function VideoPage({ pageId, version, title, fallback }: {
  pageId: string; version: number; title?: string; fallback: ReactNode;
}) {
  const [doc, setDoc] = useState<SceneDoc | null | 'loading'>('loading');
  useEffect(() => {
    let live = true;
    setDoc('loading');
    fetch(withKey(sceneUrl(pageId, version)), { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : null))
      .then((raw) => { if (live) setDoc(asSceneDoc(raw)); })
      .catch(() => { if (live) setDoc(null); });
    return () => { live = false; };
  }, [pageId, version]);

  if (doc === 'loading') {
    return <div className="w-full" data-testid="vp-loading" style={{ aspectRatio: '16 / 9' }} aria-busy="true" />;
  }
  if (!doc) return <>{fallback}</>;
  return <VideoPlayer doc={doc} pageId={pageId} version={version} title={title} />;
}

export default VideoPage;
