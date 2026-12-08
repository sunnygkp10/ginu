/**
 * The interactive terminal (side-navigation design.md §2): stdin on,
 * binary in, resize out. `Term.tsx` stays a correct read-only renderer for
 * agent cards; this is the other shape xterm.js needs to take on for a
 * pty's byte stream, kept as its own component rather than a mode switch
 * bolted onto `Term`.
 */

import { useEffect, useRef } from 'react';
import type { Terminal } from '@xterm/xterm';
import type { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import { typeSize } from '../app/type';
import { themePalette, useFitResize } from './xterm';
import { bindTerminalKeys, shimKeyEvent } from './keymap';
import { ShellFrameKind, subscribeShell, type ShellFrame } from '../connection/shellStream';
import { connection } from '../connection/connection';
import { KeyStrip, useKeyStrip } from './KeyStrip';
import { bindTerminalTouch } from './touchGestures';
import { createCtrlLatch, pressStripKey, type StripKey } from './touchKeys';
import { useLive } from '../store/live';
import { prefersReducedMotion } from '../app/reducedMotion';

// Backpressure (§2): "the same policy as the server's, on the other end."
// `write()`'s callback fires once xterm.js has actually rendered a chunk;
// past this many outstanding, the browser's own paint loop is the
// bottleneck rather than the network, and growing an unbounded queue of
// writes it hasn't gotten to yet just delays the moment the screen catches
// up. Dropping the incoming chunk and asking for a repaint — the same
// repair the server's own truncation triggers on itself — is cheaper.
const MAX_OUTSTANDING = 8;

export function LiveTerm({ id, onAltChange, onClipped, onAttachError, readOnly = false }: {
  id: string;
  /** Preserve the final output of an exited shell without accepting input. */
  readOnly?: boolean;
  /** the terminal entered or left its alternate screen (design §2: the
   *  pane header's faint `alt` marker — scrollback means nothing there) */
  onAltChange?: (alt: boolean) => void;
  /** a repaint repaired the screen after bytes were dropped — the pump's
   *  truncation or this client's own backpressure (design §5's `clipped`) */
  onClipped?: () => void;
  /** the host refused the attach; `why` is the ack's reason */
  onAttachError?: (why: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const wrapper = useRef<HTMLDivElement>(null);
  // sticky Ctrl for the phone's key strip; one per terminal, never active on a desktop
  const latch = useRef(createCtrlLatch()).current;
  const readOnlyRef = useRef(readOnly); readOnlyRef.current = readOnly;
  const term = useRef<Terminal | null>(null);
  const fit = useRef<FitAddon | null>(null);
  // read through refs so the attach effect stays keyed on the id alone
  const altCb = useRef(onAltChange);
  const clipCb = useRef(onClipped);
  altCb.current = onAltChange;
  clipCb.current = onClipped;
  const attachErrCb = useRef(onAttachError);
  attachErrCb.current = onAttachError;
  // Which shell, and which connection, this pane's outstanding
  // `shell.attach` was sent for. Stamped where the frame actually goes
  // out rather than at render, so the two effects below can never
  // disagree about whether one has been sent — see the re-attach effect.
  const attachedOn = useRef<{ id: string; epoch: number } | null>(null);
  const bindEpoch = useLive((s) => s.bindEpoch);

  useEffect(() => {
    let disposed = false;
    let attached = false;
    let unsubscribe: (() => void) | null = null;
    let stopAppearance: (() => void) | null = null;
    let unbindKeys: (() => void) | null = null;
    let unbindTouch: (() => void) | null = null;
    const outstanding = { current: 0 };
    const askedRepaint = { current: false };

    (async () => {
      const [{ Terminal }, { FitAddon }] = await Promise.all([
        import('@xterm/xterm'),
        import('@xterm/addon-fit'),
      ]);
      if (disposed || !host.current) return;

      const t = new Terminal({
        theme: themePalette(),
        fontFamily: 'IBM Plex Mono, monospace',
        fontSize: typeSize('body'),
        // the terminal's cell height, a grid metric the rows count
        // derives from — not a type role (Term.tsx's comment stands here too)
        lineHeight: 1.35,
        disableStdin: readOnlyRef.current,
        cursorBlink: !prefersReducedMotion(),
        // a pty emits real CRLF; converting it corrupts absolute positioning
        convertEol: false,
      });
      const fitAddon = new FitAddon();
      t.loadAddon(fitAddon);
      t.open(host.current);
      fitAddon.fit();
      fit.current = fitAddon;
      term.current = t;
      // The canvas follows the same live theme/type preference as the surrounding UI.
      const motion = matchMedia('(prefers-reduced-motion: reduce)');
      const appearance = () => {
        if (disposed) return;
        t.options.theme = themePalette();
        t.options.fontSize = typeSize('body');
        t.options.cursorBlink = !motion.matches;
        fitAddon.fit();
      };
      const observer = new MutationObserver(appearance);
      observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'style'] });
      motion.addEventListener('change', appearance);
      stopAppearance = () => { observer.disconnect(); motion.removeEventListener('change', appearance); };
      // Term.tsx's lesson: a mount landing mid occupant-swap can measure a
      // transitional width, so fit once more next frame once the swap has
      // actually painted.
      requestAnimationFrame(() => { if (!disposed) fitAddon.fit(); });

      t.buffer.onBufferChange((buf) => altCb.current?.(buf.type === 'alternate'));

      const guardedWrite = (data: Uint8Array) => {
        if (outstanding.current >= MAX_OUTSTANDING) {
          if (!askedRepaint.current) {
            askedRepaint.current = true;
            connection.sendShellRepaintRequest(id);
          }
          return;
        }
        outstanding.current += 1;
        t.write(data, () => {
          outstanding.current = Math.max(0, outstanding.current - 1);
        });
      };

      unsubscribe = subscribeShell(id, (frame: ShellFrame) => {
        if (frame.kind === ShellFrameKind.Repaint) {
          // The payload already carries the alt-screen re-entry plus the
          // captured pane text (manager.py's `_repair`); `reset()` first
          // so the client leaves whatever state the drop left it in
          // before the repaint paints back over it (§1.4).
          askedRepaint.current = false;
          outstanding.current = 0;
          t.reset();
          guardedWrite(frame.payload);
          // the marker is the client's own read of a repaint arriving —
          // not the first paint after attach, which arrives as Seed
          clipCb.current?.();
        } else {
          // Output and the one-time attach Seed both write straight through.
          guardedWrite(frame.payload);
        }
      });

      // The pane appearing is the real ack (manager.py's `attach` doc) —
      // no onAck handler needed here.
      // a refused attach (a dead shell, an unknown id) has nothing to
      // detach later — sending one anyway is a "not attached" toast
      attachedOn.current = { id, epoch: useLive.getState().bindEpoch };
      connection.command('shell.attach', { id, cols: t.cols, rows: t.rows },
                         (ok, why) => { attached = ok; if (!ok) attachErrCb.current?.(why || 'The host could not attach this terminal.'); });

      unbindKeys = bindTerminalKeys({
        host: () => host.current,
        send: (bytes) => connection.sendShellInput(id, bytes),
        getSelection: () => t.getSelection(),
        copy: (text) => { void navigator.clipboard?.writeText(text).catch(() => {}); },
      });
      t.attachCustomKeyEventHandler((e) => disposed || readOnlyRef.current || shimKeyEvent(e));

      unbindTouch = bindTerminalTouch(host.current, t);

      t.onData((data) => {
        // a latched Ctrl from the key strip turns the next typed character into its control character
        if (!disposed && !readOnlyRef.current) connection.sendShellInput(id, new TextEncoder().encode(latch.filter(data)));
      });

      t.onResize(({ cols, rows }) => {
        if (!readOnlyRef.current) connection.command('shell.resize', { id, cols, rows });
      });
    })();

    return () => {
      disposed = true;
      unsubscribe?.();
      stopAppearance?.();
      unbindKeys?.();
      unbindTouch?.();
      latch.clear();
      if (attached && !readOnlyRef.current) connection.command('shell.detach', { id });
      const terminal = term.current;
      if (terminal) {
        terminal.options.disableStdin = true;
        // xterm's Viewport constructor queues an uncancelled initial sync
        // with setTimeout. A rapid unmount must let that queued task finish
        // before disposing its renderer. Stream/input stop above immediately;
        // only local renderer disposal waits for the next task, not an animation.
        window.setTimeout(() => terminal.dispose(), 0);
      }
      term.current = null;
      fit.current = null;
    };
    // one attachment per shell id per mount — re-running this on anything
    // else would fork a second pty onto the same shell. A reconnect is
    // NOT that: it is the separate effect below, which re-sends
    // `shell.attach` and leaves the terminal alone, and `bindEpoch` must
    // never join this dependency list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  /**
   * Ask for the attachment again on a new connection. A drop used to unmount
   * this pane, so the mount attach above came round again for free; after the freeze
   * the pane is still here, the terminal still holds its screen, and the
   * SERVER-side attachment is gone — `register_client_gone` hands the
   * dead `_Client` to `ShellManager.detach_all`. Nothing else re-sends
   * it, so without this the pane comes back looking alive and takes no
   * keystrokes.
   *
   * This sends `shell.attach` and nothing else. It does not touch
   * `term.current`, which is the whole point: disposing the instance
   * would throw away the screen the freeze exists to keep. A repeat
   * attach from a client the manager still knows about is safe — it
   * takes the new geometry and repaints rather than forking a second pty
   * (`vori/shell/manager.py`'s `attach`) — and a refused one toasts,
   * which is the honest answer when the shell died during the drop.
   */
  useEffect(() => {
    if (readOnlyRef.current) return;
    const sent = attachedOn.current;
    // Nothing of ours is outstanding for this pane: the xterm import is
    // still in flight, or `id` just changed. Either way the mount effect
    // has an attach still to send, it will go out on the current
    // connection, and it stamps itself — so this must not send one too.
    if (!sent || sent.id !== id) return;
    if (sent.epoch === bindEpoch) return;
    const t = term.current;
    if (!t) return;
    attachedOn.current = { id, epoch: bindEpoch };
    connection.command('shell.attach', { id, cols: t.cols, rows: t.rows });
  }, [id, bindEpoch]);

  useEffect(() => { if (term.current) term.current.options.disableStdin = readOnly; }, [readOnly]);

  useFitResize(host, fit);

  const strip = useKeyStrip(wrapper, readOnly);
  useEffect(() => { if (!strip.visible) latch.clear(); }, [strip.visible, latch]);
  const sendKey = (key: StripKey) => {
    const t = term.current;
    if (!t || readOnlyRef.current) return;
    const bytes = pressStripKey(key, latch, t.modes.applicationCursorKeysMode);
    if (bytes) connection.sendShellInput(id, new TextEncoder().encode(bytes));
  };

  // Padding on a wrapper, never on the element xterm attaches to: the fit
  // addon measures that element and xterm absolutely positions its own
  // layers inside it (Term.tsx's lesson, carried over unchanged).
  return (
    <div ref={wrapper} className="h-full w-full overflow-hidden px-md py-sm" data-key-scope="terminal"
         // with the phone's keyboard and key strip up, the terminal ends where they begin
         style={strip.inset > 0 ? { paddingBottom: strip.inset } : undefined}>
      <div ref={host} className="h-full w-full overflow-hidden" />
      {strip.visible && strip.placement && <KeyStrip placement={strip.placement} latch={latch} onKey={sendKey} />}
    </div>
  );
}
