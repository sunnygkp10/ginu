/**
 * The top bar's one door for "I need something": a single question-mark
 * icon that opens a two-entry menu — Help (the bundled guide, /help) and
 * Feedback (the feedback sheet, offered only when the backend serves it).
 * It replaces two separate text items; each entry does exactly what its
 * old item did. The phone's Settings/More rows (HelpSettingsRow,
 * FeedbackSettingsRow) are unchanged.
 */

import { CircleHelp, MessageSquare } from 'lucide-react';
import { useRef, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { AnchoredPopover } from '../components/AnchoredPopover';
import { ICON } from '../components/icons';
import { Tooltip } from '../components/Tooltip';
import { useFeedbackShell, useFeedbackWired } from '../feedback/FeedbackModule';

function Item({ icon, onSelect, children }: { icon: ReactNode; onSelect: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      role="menuitem"
      onClick={onSelect}
      className="vori-tap-min flex w-full items-center gap-sm rounded-sm px-sm py-xs text-left text-body text-fg-muted transition hover:bg-hover hover:text-fg"
    >
      {icon}
      {children}
    </button>
  );
}

export function HelpMenu() {
  const navigate = useNavigate();
  const feedbackWired = useFeedbackWired();
  const anchor = useRef<HTMLButtonElement | null>(null);
  const [open, setOpen] = useState(false);
  const pick = (run: () => void) => () => { setOpen(false); run(); };
  return (
    <>
      <Tooltip content="help and feedback">
        <button
          ref={anchor}
          type="button"
          aria-label="help and feedback"
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
          className="vori-tap-min flex shrink-0 items-center text-fg-muted transition hover:text-fg"
        >
          <CircleHelp size={ICON.control} strokeWidth={1.5} />
        </button>
      </Tooltip>
      <AnchoredPopover anchor={anchor} open={open} minWidth={160}
        onClose={(reason) => { setOpen(false); if (reason === 'escape') anchor.current?.focus(); }}>
        <div role="menu" aria-label="help and feedback" className="flex flex-col gap-3xs p-2xs">
          <Item icon={<CircleHelp size={ICON.inline} strokeWidth={1.5} />} onSelect={pick(() => navigate('/help'))}>
            Help
          </Item>
          {feedbackWired && (
            <Item icon={<MessageSquare size={ICON.inline} strokeWidth={1.5} />}
              onSelect={pick(() => useFeedbackShell.getState().setOpen(true))}>
              Feedback
            </Item>
          )}
        </div>
      </AnchoredPopover>
    </>
  );
}
