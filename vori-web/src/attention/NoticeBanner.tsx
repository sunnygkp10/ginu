/**
 * The outage banner: a thin one-line strip at the top of the Home surface,
 * for service notices of `outage` severity only. Info and warning are the
 * bell's business — a banner for every message would train people to ignore
 * the one that matters.
 *
 * Same shape and mount as HomeScreen's VoiceOffBanner. One at a time: with
 * several outages live it shows the one ending last (outageBanner). Closing
 * it sends the same `notice_dismiss` the Attention card's close sends, and
 * both read the same slice, so dismissing either place dismisses both.
 *
 * Desktop: severity word, title, a "details" button that opens the
 * Attention panel, ✕. Phone: the title alone on one truncated line — the
 * whole line is the tap target for the panel (on a phone it is the existing
 * dropdown under the top bar) — and a 44px ✕. On a phone you cannot see the
 * desktop, and would assume the phone is the broken thing; that is why this
 * exists there at all.
 *
 * Never spoken, never in the transcript, no sound: it is chrome.
 */

import { X } from 'lucide-react';
import { useIsDesktop } from '../app/useBreakpoint';
import { Button } from '../components/Button';
import { MOBILE_TAP_TARGET } from '../components/CloseButton';
import { pendingAct } from '../components/pendingAction';
import { PendingButton } from '../components/PendingButton';
import { outageBanner, useLiveNotices } from './notices';
import { useStage } from './stage';
import { ROW_RULE } from '../components/Divider';

export function NoticeBanner() {
  const live = useLiveNotices();
  const isDesktop = useIsDesktop();
  const openPanel = useStage((s) => s.openPanel);
  const notice = outageBanner(live);
  if (!notice) return null;

  const close = (
    <PendingButton
      aria-label="close outage notice"
      onClick={() => pendingAct('notice_dismiss', { id: notice.id })}
      className={isDesktop
        ? 'vori-tap-min shrink-0 text-fg-faint transition hover:text-fg'
        : MOBILE_TAP_TARGET}
    >
      <X size={isDesktop ? 15 : 18} strokeWidth={1.5} />
    </PendingButton>
  );

  if (!isDesktop) {
    return (
      <div role="status" data-notice-banner
           className={`flex shrink-0 items-center gap-sm bg-raised py-2xs pl-lg pr-sm text-body text-fg ${ROW_RULE.below}`}
           style={{ borderLeft: '2px solid var(--error)' }}>
        <button type="button" onClick={() => openPanel(true)}
                className="min-w-0 flex-1 truncate py-sm text-left">
          {notice.title}
        </button>
        {close}
      </div>
    );
  }

  return (
    <div role="status" data-notice-banner
         className={`flex shrink-0 items-center gap-md bg-raised px-lg py-sm text-body text-fg ${ROW_RULE.below}`}
         style={{ borderLeft: '2px solid var(--error)' }}>
      <span className="font-mono text-label font-semibold uppercase" style={{ color: 'var(--error)' }}>
        outage
      </span>
      <span className="min-w-0 truncate">{notice.title}</span>
      <Button variant="secondary" size="compact" className="ml-auto shrink-0" onClick={() => openPanel(true)}>
        details
      </Button>
      {close}
    </div>
  );
}
