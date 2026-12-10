import { PendingButton } from './PendingButton';
/**
 * File attach (attach brief): the browser hands vori BYTES,
 * always — never a local path, because this browser may be a phone or a
 * remote client where no shared filesystem exists. One code path for the
 * picker, drag-and-drop and paste: POST the file to the host's /attach
 * (constrained uploads dir, size-capped), then the `attach` act tells
 * the turn the host path plus the ORIGINAL filename, so vori can refer
 * to the file the way the user thinks of it. One shared component for
 * the input row and the VoiceBar — not two copies.
 */

import { Paperclip } from 'lucide-react';
import { useRef, useState } from 'react';
import { connection } from '../connection/connection';
import { withKey } from '../connection/launchKey';
import { useLive } from '../store/live';
import { useWired } from '../store/wired';
import { ICON } from './icons';

function httpBase(): string {
  return connection ? connectionHttpBase() : location.origin;
}

function connectionHttpBase(): string {
  // the ws url is the one source of truth for where the server lives
  const ws = (connection as unknown as { url?: string }).url ?? '';
  const m = ws.match(/^wss?:\/\/([^/]+)/);
  if (m) return `${ws.startsWith('wss') ? 'https' : 'http'}://${m[1]}`;
  return location.origin;
}

function pastedName(type: string): string {
  const ext = (type.split('/')[1] || 'bin').replace(/[^a-z0-9]/gi, '');
  const t = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `pasted-${t.getFullYear()}${pad(t.getMonth() + 1)}${pad(t.getDate())}-` +
    `${pad(t.getHours())}${pad(t.getMinutes())}${pad(t.getSeconds())}.${ext}`;
}

/** Upload the files and announce each through the attach act. Shared by
 *  every gesture — button, drop, paste. */
export async function sendFiles(files: Iterable<File>): Promise<void> {
  const toast = useLive.getState().toast;
  for (const file of files) {
    const name = file.name || pastedName(file.type);
    try {
      const res = await fetch(withKey(`${httpBase()}/attach`), {
        method: 'POST',
        headers: { 'X-Vori-Filename': encodeURIComponent(name) },
        body: file,
      });
      if (!res.ok) {
        toast(`✕ ${name} — ${res.status === 413 ? 'too large' : `upload failed (${res.status})`}`, true);
        continue;
      }
      const data = await res.json() as { path: string; name: string };
      connection.act('attach', { path: data.path, name: data.name });
    } catch {
      toast(`✕ ${name} — could not reach the server`, true);
    }
  }
}

/** One small icon button; the picker is hidden. `className` lets the voice bar
 *  dress it in exactly the mic/speaker button style. */
export function AttachButton({ size = ICON.control, className }: { size?: number; className?: string }) {
  const wired = useWired({ acts: ['attach'] });
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  if (!wired.wired) return null;

  return (
    <>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        onChange={async (e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = '';
          if (!files.length) return;
          setBusy(true);
          await sendFiles(files);
          setBusy(false);
        }}
      />
      <PendingButton
        aria-label="attach a file"
        title="Attach"
        pending={busy}
        disabled={busy}
        onClick={() => input.current?.click()}
        className={className}
      >
        <Paperclip size={size}
                   className={busy ? 'animate-pulse' : undefined} />
      </PendingButton>
    </>
  );
}
