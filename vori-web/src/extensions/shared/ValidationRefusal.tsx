/**
 * A save/enable refusal, inline (extshell brief) — reused later by
 * Workflows' enable-time validation and Surfaces' save-time check. The
 * standing ERROR shape used across the app: `--error` border and text, no
 * accent, no icon — the message itself, in English, is the whole
 * affordance (e.g. "`escalate` sends to `report`, which doesn't exist").
 */
export function ValidationRefusal({ message }: { message: string }) {
  if (!message) return null;
  return (
    <div
      role="alert"
      className="flex items-center gap-md rounded-md border px-md py-sm"
      style={{ borderColor: 'var(--error)' }}
    >
      <span className="min-w-0 flex-1 text-body" style={{ color: 'var(--error)' }}>{message}</span>
    </div>
  );
}
