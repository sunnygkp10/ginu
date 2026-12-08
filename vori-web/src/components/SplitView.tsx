/**
 * SPLIT VIEW — the one list-and-reader layout (Memory's Sessions, Notes and
 * Dreamer passes). Closed, the list is full width. Open, it narrows to ~30%
 * and the reader takes the rest in a raised `Sheet`; each scrolls on its own.
 * On a phone there is no split: the reader fills the screen and its close
 * control reads "Back to …", returning to the list.
 *
 * The caller owns what is selected. It passes `open` and the `reader` node;
 * while the pane slides shut the last reader stays mounted so it does not
 * go blank mid-animation. The reader is responsible for its own loader.
 * Motion is in index.css (`.vori-split`), on the shared duration/easing tokens.
 */

import { useRef, type ReactNode } from 'react';
import { CloseButton } from './CloseButton';
import { Divider } from './Divider';
import { Sheet } from './Sheet';
import { useIsDesktop } from '../app/useBreakpoint';

export function SplitView({ open, onClose, title, label, list, reader, className = '' }: {
  open: boolean;
  onClose: () => void;
  /** the reader's header line, left of the close control */
  title: ReactNode;
  /** what the reader shows, for aria and the close control: "session", "note" */
  label: string;
  list: ReactNode;
  reader: ReactNode;
  className?: string;
}) {
  const isDesktop = useIsDesktop();
  const last = useRef<{ title: ReactNode; reader: ReactNode } | null>(null);
  if (open) last.current = { title, reader };
  const shown = open ? { title, reader } : last.current;
  return (
    <div className={`vori-split w-full ${className}`} data-open={open ? 'true' : 'false'}>
      <div className="vori-split-list">{list}</div>
      <div className="vori-split-reader" aria-hidden={open ? undefined : true} {...(open ? {} : { inert: '' })}>
        {shown && (
          <Sheet level="raised" as="section" aria-label={label} className="flex h-full min-h-0 flex-col">
            <div className="flex shrink-0 items-center gap-md px-lg py-sm">
              <span className="min-w-0 flex-1 truncate text-body text-fg-faint">{shown.title}</span>
              <CloseButton onClose={onClose} ariaLabel={isDesktop ? `Close ${label}` : `Back to ${label}s`} />
            </div>
            <Divider placement="row" />
            <div className="min-h-0 flex-1 overflow-y-auto" data-split-reader>{shown.reader}</div>
          </Sheet>
        )}
      </div>
    </div>
  );
}
