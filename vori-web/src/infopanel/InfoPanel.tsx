/**
 * The shared flyout: an OVERLAY from the right, not a split. Addendum §1
 * ("Info flyout") is explicit that this is not a modal — the page behind
 * it does not dim and stays interactive — and that it "can share the
 * scratchpad's geometry", which is exactly the trap to avoid: the
 * scratchpad earns its grid column because it is a workspace the user
 * drags content into. A flyout is read-only chrome explaining something;
 * giving it a grid column means every screen's content reflows the
 * instant someone clicks an ⓘ, which is a layout cost paid for a tooltip.
 * So this is `position: fixed`, painted above the top bar and the nav
 * rail (nothing is excluded from what it can sit over), and the grid
 * underneath never sees it — verified by measuring the content's
 * bounding box before and after open.
 *
 * Width is `max(340px, 20vw)`: 20% is the ceiling (so a 4K monitor
 * doesn't hand a flyout half the desktop), 340px is the floor (so a
 * 1280px laptop doesn't hand a code fence 220px to live in — narrower
 * than that and a fenced block stops being legible before it even needs
 * to scroll). The floor wins on anything under ~1700px wide, which is
 * most of what this ships to; that's by design, not a bug to tighten
 * away.
 *
 * On a narrow viewport the 20%/340px rule has nothing to be a percentage
 * OF — 340px can exceed the whole screen — so mobile gets the app's
 * other overlay shape instead: the same bottom sheet used for the
 * scratchpad and the voice sheet (`vori-sheet-*`), full width, ~70%
 * height, content behind still visible through the untouched top strip.
 *
 * The attention panel opts into a third shape instead (`mobileVariant:
 * 'dropdown'`): full width, but anchored under the top bar rather than
 * rising off the bottom edge (`vori-dropdown-*`, translateY from above,
 * the sheet's own duration tokens). It is the bell's panel on a phone —
 * the same toggle, same content, same click-out/Esc — just hung from
 * the control that opens it instead of borrowing the sheet shape every
 * other flyout uses.
 *
 * Reuses the scratchpad's MarkdownView for the body — one markdown
 * grammar in the app — but a caller with non-markdown content (the
 * attention panel's tier cards) passes `children` instead. `title`,
 * `markdown`/`children`, `open` and `onClose` are the only props most
 * callers need; `closeOnEscape` / `ignoreCloseSelector` exist only so a
 * caller that already owns its own toggle (the attention bell) can avoid
 * double-handling a key or a click on that toggle.
 */

import { useCallback, useEffect, useRef, type ReactNode } from 'react';
import { useAction } from '../keys/useAction';
import { phaseClass, usePresence } from '../app/motion';
import { useIsDesktop } from '../scratchpad/panel';
import { CloseButton } from '../components/CloseButton';
import { Sheet } from '../components/Sheet';
import MarkdownView from '../scratchpad/MarkdownView';
import { ICON } from '../components/icons'
import { Divider, ROW_RULE } from '../components/Divider';

export interface InfoPanelProps {
  open: boolean;
  onClose: () => void;
  title: string;
  /** markdown source, rendered by the scratchpad's MarkdownView. Ignored
   *  if `children` is given. */
  markdown?: string;
  /** non-markdown body content — the attention panel's cards, for one. */
  children?: ReactNode;
  /** false for a keyboard/voice-initiated open or close (motion rule 4):
   *  mounts/unmounts instantly instead of sliding. Default true. */
  animate?: boolean;
  /** the panel owns Esc-to-close by default; a caller whose own toggle
   *  already listens for Esc (the attention bell) sets this false to
   *  avoid the two handlers racing on the same keypress. */
  closeOnEscape?: boolean;
  /** click-out closes the panel; elements matching this selector (the
   *  caller's own toggle button) are exempt, so clicking the toggle
   *  doesn't close-then-reopen in the same gesture. */
  ignoreCloseSelector?: string;
  /** the phone shape: `'sheet'` (default) is the shared bottom sheet
   *  every other flyout uses; `'dropdown'` hangs the panel under the top
   *  bar instead — the attention panel's shape, so the bell's panel
   *  stays anchored to the bell rather than rising off the bottom edge. */
  mobileVariant?: 'sheet' | 'dropdown';
  /** a quiet row under the body, outside its scroll — the ⓘ panels put
   *  the tour replay here (tours/EntryPoints.tsx) */
  footer?: ReactNode;
  /** right-aligned in the title row — the ⓘ panels put Ask vori here
   *  (help/AskVoriButton.tsx), so every surface gets it from the shell */
  titleAction?: ReactNode;
}

export function InfoPanel({
  open, onClose, title, markdown, children, animate = true,
  closeOnEscape = true, ignoreCloseSelector, mobileVariant = 'sheet', footer, titleAction,
}: InfoPanelProps) {
  const isDesktop = useIsDesktop();
  const presence = usePresence(open, animate);
  const boxRef = useRef<HTMLDivElement | null>(null);
  // usePresence's own ref is an opaque callback (it only tracks the node
  // internally, for transition-end timing) — click-out needs a queryable
  // one, so this merges the two onto the same element.
  const setBoxRef = useCallback((node: HTMLDivElement | null) => {
    boxRef.current = node;
    presence.ref(node);
  }, [presence.ref]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement;
      if (boxRef.current?.contains(t)) return;
      if (ignoreCloseSelector && t.closest(ignoreCloseSelector)) return;
      onClose();
    };
    window.addEventListener('pointerdown', onDown);
    return () => window.removeEventListener('pointerdown', onDown);
  }, [open, onClose, ignoreCloseSelector]);

  useAction('overlay.close', () => onClose(), { enabled: open && closeOnEscape });

  if (!presence.mounted) return null;

  const body = children ?? (markdown !== undefined ? <MarkdownView text={markdown} narrow={!isDesktop} bump /> : null);

  const dropdown = !isDesktop && mobileVariant === 'dropdown';
  const dock = dropdown ? 'top' : 'bottom';
  // the phone sheet stops above the bottom chrome (strip and tab bar) so mute stays reachable
  const phoneClass = dropdown
    ? `fixed inset-x-0 z-[60] flex max-h-[70vh] flex-col overflow-hidden ${phaseClass('dropdown', presence.phase, presence.instant)}`
    : `fixed inset-x-0 z-[60] flex flex-col overflow-hidden ${phaseClass('sheet', presence.phase, presence.instant)}`;
  const style = isDesktop
    ? { width: 'max(480px, 35vw)' }
    : dropdown ? { top: 'var(--phone-topbar-h, 56px)' }
      : { bottom: 'var(--phone-tabbar-h, 112px)', height: '70%' };

  const content = (
    <div className="vori-panel-content flex h-full min-h-0 flex-col">
      {/* the overlay header band, as a Dialog's: the band tint, parted from the
          body by the row Divider. It is the top bar's own height, because the
          panel covers the top bar and the two edges meet. */}
      <div className="flex h-14 shrink-0 items-center gap-md bg-band px-lg md:h-12">
        <span className="min-w-0 flex-1 truncate text-heading font-semibold text-fg">{title}</span>
        {titleAction}
        <CloseButton onClose={onClose} size={ICON.control} />
      </div>
      <Divider placement="row" />
      <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-lg">
        {body}
      </div>
      {footer && <div className={`flex shrink-0 px-lg py-sm ${ROW_RULE.above}`}>{footer}</div>}
    </div>
  );

  // the desktop panel is a Sheet overlay (frosted by glass.css where allowed);
  // the phone variants stay solid (design §4.5: the phone is solid until measured)
  if (isDesktop) {
    return (
      <Sheet
        level="overlay" flush="right" ref={setBoxRef} role="dialog" aria-label={title}
        className={`fixed inset-y-0 right-0 z-[60] flex flex-col overflow-hidden ${phaseClass('panel', presence.phase, presence.instant)}`}
        style={style}
      >
        {content}
      </Sheet>
    );
  }
  return (
    <>
      {!dropdown && (
        // the dim behind the phone sheet; it ends where the bottom chrome begins
        <div aria-hidden className={`vori-scrim fixed inset-x-0 top-0 z-[59] ${phaseClass('modal-scrim', presence.phase, presence.instant)}`}
             style={{ bottom: 'var(--phone-tabbar-h, 112px)' }} />
      )}
      <Sheet level="overlay" dock={dock} ref={setBoxRef} role="dialog" aria-label={title} className={phoneClass} style={style}>
        {content}
      </Sheet>
    </>
  );
}
