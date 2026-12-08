/**
 * Vitals: the machine's CPU and memory as the session reports them, in
 * the corner of the system overview. Two readouts with a sparkline each —
 * the line is a ring buffer of the slice's samples kept here, so it
 * starts short and grows as the session runs; nothing is invented. Tokens
 * only; the current value in fg, the history in the muted step.
 *
 * A third, sparkline-less row (browser-audio design.md §3.3, Step 4a)
 * reads `session.audio` the same tolerant way: absent on an older backend
 * (frontend-must-tolerate-old-backend) simply omits the row, same as a
 * fresh session with cpu_pct/mem_pct still at their zero default reads as
 * 0% rather than a crash.
 *
 * The gpu row follows the same rule: `gpu_pct` is absent from an older
 * backend and null where the machine can't report it (not macOS, or a
 * failed read), and either way the row is not drawn — never a 0, never a
 * held-over value. Unified memory means there is no separate GPU memory row.
 */

import { useEffect, useRef, useState } from 'react';
import { useSession } from '../store/slices';
import { Sheet } from './Sheet';

const KEEP = 60;

function Spark({ values, color }: { values: number[]; color: string }) {
  const w = 72, h = 18;
  if (values.length < 2) {
    return <svg width={w} height={h} aria-hidden><line x1={0} y1={h - 1} x2={w} y2={h - 1} stroke="var(--line)" strokeWidth={1} /></svg>;
  }
  const step = w / (KEEP - 1);
  const x0 = w - step * (values.length - 1);
  const pts = values.map((v, i) => `${(x0 + i * step).toFixed(1)},${(h - 1 - (Math.min(100, Math.max(0, v)) / 100) * (h - 2)).toFixed(1)}`);
  return (
    <svg width={w} height={h} aria-hidden>
      <line x1={0} y1={h - 1} x2={w} y2={h - 1} stroke="var(--line)" strokeWidth={1} />
      <polyline points={pts.join(' ')} fill="none" stroke={color} strokeWidth={1.25} strokeLinejoin="round" />
    </svg>
  );
}

export function Vitals() {
  const cpu = useSession((s) => s.data.cpu_pct);
  const mem = useSession((s) => s.data.mem_pct);
  const audio = useSession((s) => s.data.audio);
  const gpuRaw = useSession((s) => s.data.gpu_pct);
  const gpu = typeof gpuRaw === 'number' && Number.isFinite(gpuRaw) ? gpuRaw : null;
  const hist = useRef<{ cpu: number[]; mem: number[]; gpu: number[] }>({ cpu: [], mem: [], gpu: [] });
  const [, bump] = useState(0);
  useEffect(() => {
    hist.current.cpu = [...hist.current.cpu, cpu].slice(-KEEP);
    hist.current.mem = [...hist.current.mem, mem].slice(-KEEP);
    // History only while there is a reading: a gap clears it, so the line
    // never bridges an unreadable stretch with stale points.
    hist.current.gpu = gpu === null ? [] : [...hist.current.gpu, gpu].slice(-KEEP);
    bump((n) => n + 1);
  }, [cpu, mem, gpu]);
  const row = (label: string, value: number, values: number[], color: string) => (
    <div className="flex items-center gap-sm">
      <span className="w-7 font-mono text-label text-fg-faint">{label}</span>
      <Spark values={values} color={color} />
      <span className="w-9 text-right font-mono text-label text-fg">{Math.round(value)}%</span>
    </div>
  );
  // Native has nothing interesting to add here — only the browser path earns
  // a row, since "is the app's audio window even attached" is exactly the
  // question this corner exists to answer for it.
  // That path is unreachable from a current session: decision 0036 rejected
  // the local-desktop browser backend, `CFG.AUDIO_BACKEND` is
  // gone, and `state/schema.py:97-108` says `backend` is now "native",
  // always. The branch stays anyway, deliberately — that same comment keeps
  // the browser shape legal so an older Python on this machine, or a client
  // built against the removed backend, still parses. This is the frontend
  // tolerating an old backend, not a live feature.
  const audioLabel = audio && audio.backend === 'browser'
    ? (audio.client === 'ready' ? audio.posture : 'waiting for the audio window')
    : null;
  return (
    <Sheet level="raised" className="flex flex-col gap-2xs px-sm py-sm">
      {row('cpu', cpu, hist.current.cpu, 'var(--thinking)')}
      {row('mem', mem, hist.current.mem, 'var(--fg-muted)')}
      {gpu !== null && row('gpu', gpu, hist.current.gpu, 'var(--thinking)')}
      {audioLabel && (
        <div className="flex items-center gap-sm">
          <span className="w-7 font-mono text-label text-fg-faint">mic</span>
          <span className="font-mono text-label text-fg">browser · {audioLabel}</span>
        </div>
      )}
    </Sheet>
  );
}
