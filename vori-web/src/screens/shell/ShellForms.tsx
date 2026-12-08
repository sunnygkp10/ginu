/** Commands are acknowledged before anything closes. */
import { useRef, useState } from 'react';
import { connection } from '../../connection/connection';

export function shellCommand(name: string, params: Record<string, unknown>): Promise<unknown> {
  return new Promise((resolve, reject) => connection.command(name, params, (ok, why, data) => {
    if (ok) resolve(data); else reject(new Error(why || 'The host could not complete this action.'));
  }));
}
export function useShellAction() {
  const guard = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const run = async (action: () => Promise<void>) => {
    if (guard.current) return;
    guard.current = true; setPending(true);
    try { await action(); setError(''); } catch (cause) { setError(cause instanceof Error ? cause.message : 'The action failed. Try again.'); }
    finally { guard.current = false; setPending(false); }
  };
  return { pending, error, setError, run };
}
