import type { ReactNode } from 'react';
import { Info, TriangleAlert } from 'lucide-react';
import { ICON } from './icons'

/**
 * The one in-flow message: an error, a warning or a note.
 *
 * `tone` picks the colour and the live-region role: `error` is
 * `role="alert"`, `warning` and `info` are `role="status"`. The colours are
 * existing tokens (`--error`, `--accent` for something that wants a look,
 * `--fg-muted` for a plain note), never a new one.
 *
 * Two shapes. The default is a bordered box (`rounded-md border px-lg py-md`),
 * for a blocking message or one with an `action`. `bare` drops the box and
 * keeps the icon and the text, for a message that sits under a field or in a
 * row and must not move the layout around it.
 *
 * An error that belongs to one field goes in that Field's `error` slot, not
 * here.
 */
export type InlineAlertTone = 'error' | 'warning' | 'info';

const COLOUR: Record<InlineAlertTone, string> = {
  error: 'var(--error)',
  warning: 'var(--accent)',
  info: 'var(--fg-muted)',
};

export function InlineAlert({ tone, bare = false, action, stacked = false, icon, children, className = '', role, ...rest }: {
  tone: InlineAlertTone;
  bare?: boolean;
  /** a button offered at the right of the message (retry, re-check). */
  action?: ReactNode;
  /** put `action` on its own row under the message instead of beside it
   *  (several buttons, or a narrow notice). */
  stacked?: boolean;
  /** swap the tone's icon for a more specific one (a fingerprint, a timer). */
  icon?: ReactNode;
  children: ReactNode;
  className?: string;
  /** overrides the tone's default role; pass `role={undefined}`-style opt-outs sparingly. */
  role?: 'alert' | 'status';
  'data-testid'?: string;
  id?: string;
  'aria-label'?: string;
  'aria-live'?: 'polite' | 'assertive' | 'off';
}) {
  const Icon = tone === 'info' ? Info : TriangleAlert;
  const text = <span className="text-body" style={{ color: tone === 'error' ? 'var(--error)' : 'var(--fg)' }}>{children}</span>;
  const box = bare ? '' : ' rounded-md border px-lg py-md';
  return (
    <div
      {...rest}
      role={role ?? (tone === 'error' ? 'alert' : 'status')}
      data-tone={tone}
      className={`flex items-start gap-sm${box} ${className}`.trim()}
      style={bare ? undefined : { borderColor: COLOUR[tone] }}
    >
      <span className="mt-3xs shrink-0" style={{ color: COLOUR[tone] }} aria-hidden="true">
        {icon ?? <Icon size={ICON.control} strokeWidth={1.5} />}
      </span>
      {stacked ? (
        <div className="flex min-w-0 flex-1 flex-col gap-md">
          {text}
          {action}
        </div>
      ) : (
        <>
          <span className="min-w-0 flex-1">{text}</span>
          {action}
        </>
      )}
    </div>
  );
}
