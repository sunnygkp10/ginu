import { PageHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
/**
 * The detail scaffold every area's single-item view sits inside
 * (extshell brief): header (name, spoken form, use-when, a source strip
 * slot), a body slot for whatever the area itself renders, and a
 * linked-items strip slot. Two renderings of the same content — Agents
 * and Surfaces use `variant="page"` (their own route), Integrations and
 * Triggers use `variant="modal"` (four fields and a status don't earn a
 * page) — built on the app's one `Dialog` rather than a second
 * dialog implementation.
 */
import type { ReactNode } from 'react';
import { Dialog } from '../../components/Dialog';

function DetailContent({ name, spoken, useWhen, sourceStrip, headerExtra, linkedItems, children, titled }: {
  name: string;
  /** the name is already the dialog's title, so the body does not repeat it */
  titled?: boolean;
  spoken?: string;
  useWhen?: string;
  sourceStrip?: ReactNode;
  headerExtra?: ReactNode;
  linkedItems?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="vori-content-enter flex flex-col gap-lg">
      {titled ? (
        <div className="flex flex-col gap-sm">
          {spoken && <span className="font-mono text-body text-fg-faint">“{spoken}”</span>}
          <Presence>{useWhen && <p className="text-body text-fg-muted">{useWhen}</p>}</Presence>
          {headerExtra}
          {sourceStrip}
        </div>
      ) : (
        <PageHeader
          info={spoken ? <span className="font-mono text-body text-fg-faint">“{spoken}”</span> : undefined}
          description={(
            <>
              <Presence>{useWhen && <p className="text-body text-fg-muted">{useWhen}</p>}</Presence>
              {headerExtra}
              {sourceStrip}
            </>
          )}
        >
          {name}
        </PageHeader>
      )}
      <Presence>{children && <div className="flex-1">{children}</div>}</Presence>
      {linkedItems}
    </div>
  );
}

export function ExtensionDetail(props: {
  name: string;
  spoken?: string;
  useWhen?: string;
  sourceStrip?: ReactNode;
  /** e.g. tier/mandate/slot chips — sits between use-when and the source strip */
  headerExtra?: ReactNode;
  linkedItems?: ReactNode;
  children?: ReactNode;
  /** modal variant: the actions, pinned in the dialog's footer band */
  footer?: ReactNode;
  variant?: 'page' | 'modal';
  /** required when variant is "modal" */
  open?: boolean;
  onClose?: () => void;
}) {
  const { variant = 'page', open = true, onClose } = props;
  if (variant === 'modal') {
    return (
      <Dialog
        open={open}
        onClose={onClose ?? (() => {})}
        size="lg"
        ariaLabel={props.name}
        title={props.name || undefined}
        footer={props.footer}
      >
        <DetailContent {...props} titled />
      </Dialog>
    );
  }
  return <DetailContent {...props} />;
}
