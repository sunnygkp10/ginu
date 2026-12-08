/** The ⋯ button and the menu it hangs. Shared by a shell's menu, the list
 *  header's and a group's, so keyboard behaviour is written once. */
import { Ellipsis } from 'lucide-react';
import { useEffect, useRef, type ReactNode } from 'react';
import { AnchoredPopover } from '../../components/AnchoredPopover';
import { IconButton } from '../../components/IconButton';
import { ICON } from '../../components/icons'

export function PopMenu({ label, open, onOpenChange, focusKey, className = '', trigger, children }: {
  label: string;
  open: boolean;
  /** Escape also hands focus back to the trigger */
  onOpenChange: (open: boolean) => void;
  /** change it when the menu swaps its contents, so focus lands on the new first item */
  focusKey?: string;
  className?: string;
  /** a labelled trigger in place of the ⋯ (the pane header's name switcher) */
  trigger?: ReactNode;
  children: ReactNode;
}) {
  const anchor = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  useEffect(() => { if (open) menu.current?.querySelector<HTMLElement>('[role^="menuitem"],input')?.focus(); }, [open, focusKey]);
  const refocus = () => anchor.current?.focus();
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const items = Array.from(menu.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not(:disabled)') ?? []);
    const i = items.indexOf(document.activeElement as HTMLElement);
    e.preventDefault();
    items[Math.max(0, Math.min(items.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))]?.focus();
  };
  return <>
    {trigger
      ? <button ref={anchor} type="button" className={className} aria-label={label} aria-haspopup="menu" aria-expanded={open}
                onClick={() => onOpenChange(!open)}>{trigger}</button>
      : <IconButton ref={anchor} size="compact" variant="ghost" tooltip={false} className={`shell-icon shell-menu-trigger ${className}`} label={label} aria-haspopup="menu" aria-expanded={open}
                    onClick={() => onOpenChange(!open)}><Ellipsis size={ICON.control} /></IconButton>}
    <AnchoredPopover anchor={anchor} open={open} onClose={(reason) => { onOpenChange(false); if (reason === 'escape') refocus(); }} minWidth={200}>
      <div ref={menu} role="menu" aria-label={label} className="shell-menu" onKeyDown={onKey}>{children}</div>
    </AnchoredPopover>
  </>;
}

export function MenuItem({ label, onClick, disabled, danger, radio, checked }: {
  label: string; onClick: () => void; disabled?: boolean; danger?: boolean;
  /** a choice among several rather than an action */
  radio?: boolean; checked?: boolean;
}) {
  return <button type="button" role={radio ? 'menuitemradio' : 'menuitem'} aria-checked={radio ? Boolean(checked) : undefined} disabled={disabled} onClick={onClick}
                 className={`shell-menu-item text-body${danger ? ' shell-menu-danger' : ''}`}>{label}</button>;
}
