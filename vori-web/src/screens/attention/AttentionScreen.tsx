/**
 * Attention page (mobile nav v2, tasks.md §2.1): the bell's panel as a page
 * on a phone, under the top bar that titles it and carries its back arrow.
 * The body is the panel's own, so resolving a card here resolves it
 * everywhere. On desktop the panel is an overlay, so the route sends you Home
 * and opens it there.
 */

import { useEffect } from 'react';
import { Navigate } from 'react-router-dom';
import { useIsDesktop } from '../../app/useBreakpoint';
import { Page } from '../../components/Page';
import { PanelBody } from '../../attention/AttentionPanel';
import { useStage } from '../../attention/stage';

export function AttentionScreen() {
  const isDesktop = useIsDesktop();
  const openPanel = useStage((s) => s.openPanel);
  useEffect(() => {
    if (isDesktop) openPanel();
  }, [isDesktop, openPanel]);
  if (isDesktop) return <Navigate replace to="/" />;
  return (
    <Page scroll data-attention-page>
      <PanelBody />
    </Page>
  );
}
