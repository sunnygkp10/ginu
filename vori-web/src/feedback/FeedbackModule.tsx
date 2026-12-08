import { InlineAlert } from '../components/InlineAlert';
import { TextArea, TextField } from '../components/Field';
import { PendingButton } from '../components/PendingButton';
import { Bug, ChevronRight, MessageSquare, Trash2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { create } from 'zustand';
import type { ActParams } from 'vori-types';
import { feedbackNotice, useAccount } from '../account/account';
import { Dialog } from '../components/Dialog';
import { RAIL_ITEM_CLASS, RailItemBody, RailTip, railItemStyle } from '../app/RailNavItem';
import { useIsDesktop } from '../app/useBreakpoint';
import { Button } from '../components/Button';
import { connection } from '../connection/connection';
import { InfoIcon } from '../infopanel/InfoIcon';
import { useWiredStore } from '../store/wired';
import { ICON } from '../components/icons'
import { Card } from '../components/Card';
import { ROW_RULE } from '../components/Divider';

type FeedbackType = 'bug' | 'feature' | 'feedback';

type PreviewData = {
  lines: string[];
  disabled: boolean;
  reason: string;
  confirmed: boolean;
  too_large?: boolean;
};

const PHONE_LOG_REASON = 'The log lives on your computer. Attach it from there.';

// An act's ack has no built-in timeout (connection.ts) — a socket that
// drops mid-flight now fails it (the fix for this bug), but nothing
// guarantees the ack even makes it that far if the session itself hangs.
// This is the sheet's own backstop: past this, silence is treated as a
// refusal rather than left to spin "Queuing…" forever.
const ACT_TIMEOUT_MS = 10_000;
// How often the receipt asks Python whether the queued report has been
// delivered yet. Local socket, one tiny act: cheap, and a lost ack just means
// the next tick asks again.
const STATUS_POLL_MS = 2_000;
const NO_RESPONSE = 'Ginu did not respond in time. Nothing was sent — try again.';

type FeedbackShellMode = 'chooser' | 'bug';

export const useFeedbackShell = create<{
  open: boolean;
  /** 'bug' = the rail's dedicated bug door: opened straight into the bug
   *  form, chooser never shown. 'chooser' = the top button's three-way pick. */
  mode: FeedbackShellMode;
  setOpen: (open: boolean, mode?: FeedbackShellMode) => void;
}>((set) => ({
  open: false,
  mode: 'chooser',
  setOpen: (open, mode = 'chooser') => set({ open, mode }),
}));

/** Unlike useWired's old-server compatibility fallback, this new module
 * requires an explicit capability list. An old backend must never show a
 * door that it cannot answer. */
export function useFeedbackWired(): boolean {
  return useWiredStore((s) => Boolean(
    s.ready && s.acts?.has('feedback_excerpt') && s.acts.has('feedback_submit'),
  ));
}

export function FeedbackSettingsRow() {
  const wired = useFeedbackWired();
  const setOpen = useFeedbackShell((s) => s.setOpen);
  if (!wired) return null;
  return (
    <button
      type="button"
      onClick={() => setOpen(true)}
      className={`flex w-full items-center gap-md py-md text-left ${ROW_RULE.below}`}
      style={{ minHeight: 44 }}
    >
      <MessageSquare size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="text-body text-fg">Send feedback</span>
        <span className="font-mono text-body text-fg-faint">Ask for something or tell us what you think</span>
      </span>
      <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
    </button>
  );
}

/** The phone's Profile row for the bug form (mobile nav v2 C6): the same door
 *  as the rail's bug button, straight into the bug form with the chooser
 *  skipped. */
export function FeedbackBugSettingsRow() {
  const wired = useFeedbackWired();
  const setOpen = useFeedbackShell((s) => s.setOpen);
  if (!wired) return null;
  return (
    <button
      type="button"
      onClick={() => setOpen(true, 'bug')}
      className={`flex w-full items-center gap-md py-md text-left ${ROW_RULE.below}`}
      style={{ minHeight: 44 }}
    >
      <Bug size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="text-body text-fg">Report a bug</span>
        <span className="font-mono text-body text-fg-faint">Something is broken or wrong</span>
      </span>
      <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
    </button>
  );
}

/** The rail's dedicated bug door, above the profile's own divider: a
 *  regular rail item (same class/style as Home, Agents, Tasks… — see
 *  RailNavItem.tsx) rather than a hand-restyled widget, so it reads as a
 *  nav destination anchored to the bottom instead of a special control
 *  crowded against the avatar. Opens the same module, straight into the
 *  bug form, chooser skipped entirely — feature request and feedback stay
 *  reachable only from the top bar's help menu. */
export function FeedbackBugRailButton() {
  const wired = useFeedbackWired();
  const setOpen = useFeedbackShell((s) => s.setOpen);
  if (!wired) return null;
  return (
    <RailTip label="Report a bug">
    <button
      type="button"
      aria-label="Report a bug"
      onClick={() => setOpen(true, 'bug')}
      className={RAIL_ITEM_CLASS}
      style={railItemStyle(false)}
    >
      <RailItemBody icon={Bug} label="Bug" />
    </button>
    </RailTip>
  );
}

function asPreview(data: unknown): PreviewData | null {
  if (!data || typeof data !== 'object') return null;
  const value = data as Record<string, unknown>;
  if (!Array.isArray(value.lines) || !value.lines.every((line) => typeof line === 'string')) return null;
  return {
    lines: value.lines,
    disabled: Boolean(value.disabled),
    reason: typeof value.reason === 'string' ? value.reason : '',
    confirmed: Boolean(value.confirmed),
    too_large: Boolean(value.too_large),
  };
}

function TypeButton({ value, current, onChange, children }: {
  value: FeedbackType;
  current: FeedbackType;
  onChange: (value: FeedbackType) => void;
  children: React.ReactNode;
}) {
  const selected = value === current;
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={() => onChange(value)}
      className={`min-h-11 flex-1 rounded-sm border px-sm text-body transition ${selected ? 'border-accent bg-raised text-fg' : 'border-line text-fg-muted'}`}
    >
      {children}
    </button>
  );
}

export function FeedbackModule() {
  const open = useFeedbackShell((s) => s.open);
  const mode = useFeedbackShell((s) => s.mode);
  const setOpen = useFeedbackShell((s) => s.setOpen);
  const wired = useFeedbackWired();
  const isDesktop = useIsDesktop();
  const [type, setType] = useState<FeedbackType>('bug');
  // the rail's bug door skips the chooser entirely — it can never leave 'bug'
  const effectiveType = mode === 'bug' ? 'bug' : type;
  const [title, setTitle] = useState('');
  const [text, setText] = useState('');
  const [contactEmail, setContactEmail] = useState('');
  const [includeLog, setIncludeLog] = useState(false);
  const [preview, setPreview] = useState<PreviewData | null>(null);
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const [receipt, setReceipt] = useState<string | null>(null);
  // 'queued' = on disk in the outbox, 'sent' = the outbox confirmed delivery
  const [delivery, setDelivery] = useState<'queued' | 'sent'>('queued');
  const statusWired = useWiredStore((s) => Boolean(s.acts?.has('feedback_status')));
  // §6.1's pre-submit notice, before the submit button and not after: this is
  // the sheet's only account state, read from the row's own hook so the two
  // surfaces cannot disagree about whether somebody is signed in.
  const account = useAccount();
  // Signed in, the account already carries an address; the field is only for
  // someone who is not.
  const askEmail = account.view.kind === 'signed-out';
  const notice = feedbackNotice(account.view.kind === 'signed-in' ? account.view.doors : null);
  const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  useEffect(() => () => {
    timersRef.current.forEach(clearTimeout);
    timersRef.current.clear();
  }, []);

  // This component stays mounted across open/close, so its state outlives the
  // dialog: after one report the receipt was still set on the next open, and
  // `canSubmit` refuses while a receipt is held — the user could never file a
  // second report. Every report starts from an empty form.
  const resetReport = (keepType = false) => {
    if (!keepType) setType('bug');
    setTitle('');
    setText('');
    setContactEmail('');
    setIncludeLog(false);
    setPreview(null);
    setPending('');
    setError('');
    setReceipt(null);
    setDelivery('queued');
  };
  // The receipt said "Queued" for good even after the server had the report.
  // While a reference is on screen and still queued, ask whether it landed; a
  // genuinely undelivered report just keeps reading Queued (and keeps retrying
  // in the outbox). An older backend without the act keeps the old behaviour.
  useEffect(() => {
    if (!open || !receipt || delivery === 'sent' || !statusWired) return;
    const timer = setInterval(() => {
      connection.act('feedback_status', { reference: receipt }, (ok, _why, data) => {
        const status = data && typeof data === 'object' ? (data as Record<string, unknown>).status : undefined;
        if (ok && status === 'sent') setDelivery('sent');
      });
    }, STATUS_POLL_MS);
    return () => clearInterval(timer);
  }, [open, receipt, delivery, statusWired]);
  useEffect(() => {
    if (open) resetReport();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // Wraps `connection.act` with `ACT_TIMEOUT_MS`: whichever of the real ack
  // or the timeout arrives first wins, and the loser is a no-op.
  const actWithTimeout = <K extends 'feedback_excerpt' | 'feedback_submit'>(
    name: K,
    params: ActParams[K],
    onAck: (ok: boolean, why: string, data: unknown) => void,
  ) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      timersRef.current.delete(timer);
      onAck(false, NO_RESPONSE, {});
    }, ACT_TIMEOUT_MS);
    timersRef.current.add(timer);
    connection.act(name, params, (ok, why, data) => {
      if (settled) return;
      settled = true;
      timersRef.current.delete(timer);
      clearTimeout(timer);
      onAck(ok, why, data);
    });
  };

  const excerpt = (action: 'build' | 'remove' | 'narrow' | 'confirm', line?: number) => {
    setPending(action);
    setError('');
    actWithTimeout('feedback_excerpt', { action, ...(line === undefined ? {} : { line }) }, (ok, why, data) => {
      setPending('');
      const next = asPreview(data);
      if (next) setPreview(next);
      if (!ok) setError(why || 'The log excerpt could not be prepared.');
    });
  };

  const chooseType = (next: FeedbackType) => {
    setType(next);
    setError('');
    setReceipt(null);
    if (next !== 'bug') {
      setIncludeLog(false);
      setPreview(null);
    }
  };

  const toggleLog = (checked: boolean) => {
    setIncludeLog(checked);
    setPreview(null);
    setError('');
    if (checked) excerpt('build');
  };

  const submit = () => {
    setPending('submit');
    setError('');
    actWithTimeout('feedback_submit', {
      kind: effectiveType, title, text,
      ...(effectiveType === 'bug' ? { include_log: includeLog } : {}),
      ...(askEmail && contactEmail.trim() ? { contact_email: contactEmail.trim() } : {}),
    }, (ok, why, data) => {
      setPending('');
      if (!ok) {
        setError(why || 'Your feedback is still here. Try again.');
        return;
      }
      const result = data && typeof data === 'object' ? data as Record<string, unknown> : {};
      const reference = typeof result.reference === 'string' ? result.reference : '';
      setReceipt(reference);
    });
  };

  const logReady = !includeLog || Boolean(preview?.confirmed);
  const canSubmit = Boolean(title.trim() && text.trim() && logReady && !pending && receipt === null);

  return (
    <Dialog open={open && wired} onClose={() => setOpen(false)} size="md" closeLabel="Close feedback"
            ariaLabel={mode === 'bug' ? 'Report a bug' : 'Feedback'}
            header={(
              <div className="flex items-center gap-sm">
                <h2 id="feedback-title" className="text-subhead font-semibold text-fg">{mode === 'bug' ? 'Report a bug' : 'Feedback'}</h2>
                <InfoIcon surface="feedback" />
              </div>
            )}
            footer={receipt === null ? (
              <>
                <Button type="button" variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
                <Button pending={pending === 'submit'} type="button" variant="primary" disabled={!canSubmit} onClick={submit}>
                  {pending === 'submit' ? 'Queuing…' : 'Submit'}
                </Button>
              </>
            ) : undefined}>
        <div className="flex flex-col gap-lg">
          {receipt !== null ? (
            <Card role="status" className="flex flex-col gap-sm">
              <span className="text-subhead font-semibold">{delivery === 'sent' ? 'Sent' : 'Queued for delivery'}</span>
              <span className="text-body text-fg-muted">
                {delivery === 'sent'
                  ? 'Ginu has your report.'
                  : 'Ginu sends this in the background. If delivery fails, it stays queued on this computer and retries.'}
              </span>
              {receipt !== '' && <span className="font-mono text-body text-fg">Reference {receipt}</span>}
              <div className="flex justify-end gap-sm pt-sm">
                <Button type="button" variant="ghost" onClick={() => setOpen(false)}>Done</Button>
                <Button type="button" variant="secondary" onClick={() => resetReport(true)}>Send another</Button>
              </div>
            </Card>
          ) : (
            <>
              {mode === 'chooser' && (
                <div role="radiogroup" aria-label="Feedback type" className="flex gap-sm">
                  <TypeButton value="bug" current={type} onChange={chooseType}>Bug</TypeButton>
                  <TypeButton value="feature" current={type} onChange={chooseType}>Feature request</TypeButton>
                  <TypeButton value="feedback" current={type} onChange={chooseType}>Feedback</TypeButton>
                </div>
              )}

              <label className="flex flex-col gap-2xs text-body text-fg-muted">
                Title
                <TextField
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                />
              </label>
              <label className="flex flex-col gap-2xs text-body text-fg-muted">
                {effectiveType === 'bug' ? 'Description' : 'Text'}
                <TextArea
                  value={text}
                  onChange={(event) => setText(event.target.value)}
                  rows={5}
                  className="resize-y"
                />
              </label>

              {effectiveType === 'bug' && (
                <Card className="flex flex-col gap-sm">
                  <label className="flex items-center gap-sm text-body text-fg">
                    <input
                      type="checkbox"
                      checked={includeLog}
                      disabled={!isDesktop}
                      onChange={(event) => toggleLog(event.target.checked)}
                    />
                    Include the last 30 minutes of this session
                  </label>
                  {!isDesktop && <span className="text-body text-fg-muted">{PHONE_LOG_REASON}</span>}
                  {isDesktop && includeLog && pending === 'build' && <span role="status" className="text-body text-fg-muted">Preparing the scrubbed preview…</span>}
                  {preview?.disabled && <span role="status" className="text-body text-fg-muted">{preview.reason}</span>}
                  {preview && !preview.disabled && (
                    <div className="flex flex-col gap-sm">
                      <span className="text-body text-fg-muted">This exact text is the upload. Remove anything you do not want to send.</span>
                      <ol aria-label="Log excerpt preview" className="max-h-64 overflow-y-auto rounded-sm border border-line bg-raised font-mono text-label">
                        {preview.lines.map((line, index) => (
                          <li key={`${index}-${line}`} className={`flex items-start gap-sm px-sm py-2xs last:after:hidden ${ROW_RULE.below}`}>
                            <span className="min-w-0 flex-1 whitespace-pre-wrap break-all">{line}</span>
                            <PendingButton pending={Boolean(pending)}
                              type="button"
                              aria-label={`Remove log line ${index + 1}`}
                              disabled={Boolean(pending)}
                              onClick={() => excerpt('remove', index + 1)}
                              className="vori-tap-min shrink-0 text-fg-faint hover:text-error"
                            >
                              <Trash2 size={ICON.inline} strokeWidth={1.5} />
                            </PendingButton>
                          </li>
                        ))}
                      </ol>
                      {preview.too_large && (
                        <Button pending={pending === 'narrow'} type="button" variant="secondary" disabled={Boolean(pending)} onClick={() => excerpt('narrow')}>Use the last 10 minutes instead</Button>
                      )}
                      {!preview.confirmed && (
                        <Button pending={pending === 'confirm'} type="button" variant="secondary" disabled={Boolean(pending)} onClick={() => excerpt('confirm')}>
                          {pending === 'confirm' ? 'Confirming…' : 'Confirm log excerpt'}
                        </Button>
                      )}
                      {preview.confirmed && <span role="status" className="text-body text-ok">Log excerpt confirmed</span>}
                    </div>
                  )}
                </Card>
              )}

              {askEmail && (
                <label className="flex flex-col gap-2xs text-body text-fg-muted">
                  Email (optional)
                  <TextField
                    type="email"
                    autoComplete="email"
                    value={contactEmail}
                    onChange={(event) => setContactEmail(event.target.value)}
                    aria-describedby="feedback-email-hint"
                  />
                  <span id="feedback-email-hint" className="text-body text-fg-faint">
                    Optional, so we can tell you when this is fixed or answered. Used only for this report.
                  </span>
                </label>
              )}
              <p className="text-body text-fg-muted">
                {askEmail
                  ? 'You are not signed in. Without an email above we cannot write to you; your reference will be on screen.'
                  : notice}
              </p>
              {error && <InlineAlert tone="error" bare>{error}</InlineAlert>}
            </>
          )}
        </div>
    </Dialog>
  );
}
