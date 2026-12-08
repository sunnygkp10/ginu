/**
 * The composer: a bordered, raised box at the foot of the conversation, with
 * Attach and Send beside it. InputRow renders it, so it is the block under
 * the transcript, and it grows UPWARD as text wraps (Shift+Enter or a long
 * line) until it reaches 40% of the window, then scrolls inside itself.
 *
 * Typed text and dictation share the box. Dictation arrives as the
 * conversation's `partial` and is drawn here while nothing is typed; the
 * server commits the final as an ordinary user turn.
 *
 * It is a real <textarea> (caret, selection, IME and paste all native) sized
 * by a hidden mirror: the mirror holds the same text in the same box, so the
 * grid cell they share is exactly as tall as the wrapped text — no measuring
 * in script, so it grows the instant the text does.
 */

import { Send } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type DragEvent, type KeyboardEvent } from 'react';
import { useAction } from '../keys/useAction';
import { useTouchDevice } from '../terminal/KeyStrip';
import { AttachButton, sendFiles } from './Attach';
import {
  CommandMenu, matchCommands, parseLine, resolveCommand, runCommand, RESULT_HOLD_MS,
  useCommands, type CommandResult,
} from './CommandMenu';
import { PendingButton } from './PendingButton';
import { OUTLINED_BTN, OUTLINED_ACTIVE } from './stripButton';
import { useConversation } from '../store/slices';
import { sayTyped } from '../store/sayTyped';
import { useWired } from '../store/wired';
import { ICON } from './icons';

/** drag-and-drop funnels into the same byte-transfer path as the attach button */
export const fileDropProps = {
  onDragOver: (e: DragEvent) => e.preventDefault(),
  onDrop: (e: DragEvent) => {
    e.preventDefault();
    const files = Array.from(e.dataTransfer?.files ?? []);
    if (files.length) void sendFiles(files);
  },
};

/** Shared by the textarea and its mirror — they must lay text out identically. */
const TEXT = 'min-w-0 whitespace-pre-wrap break-words font-mono text-body [grid-area:1/1]';

export function Draft() {
  const partial = useConversation((s) => s.data.partial);
  const sayWired = useWired({ acts: ['say'] });
  const touch = useTouchDevice();
  const [text, setText] = useState('');
  // A partial the user has finished with: sent, or dismissed with Escape. Without
  // this the ghost springs straight back the moment the field clears and
  // there is no way to be rid of a stuck one.
  const [dismissed, setDismissed] = useState('');
  const inputRef = useRef<HTMLTextAreaElement>(null);

  // Dictation shows in the draft while nothing is typed; the first typed
  // character takes over.
  const showPartial = Boolean(partial) && !text && partial !== dismissed;

  // -- the `/` command bar (vori/commands.py) --------------------------------
  // A line that opens with a slash is a command, not a turn: it never
  // reaches `say`. Everything about which commands exist comes off the
  // server's registry query — see CommandMenu.tsx.
  const all = useCommands();
  const cmdWired = useWired({ acts: ['session_command'], queries: ['session.commands'] });
  const parsed = parseLine(text);
  const isCommand = Boolean(parsed) && cmdWired.wired;
  const [sel, setSel] = useState(0);
  const [result, setResult] = useState<CommandResult | null>(null);
  const [sending, setSending] = useState(false);
  const [running, setRunning] = useState<string | null>(null);
  const matches = useMemo(
    () => (parsed?.typing ? matchCommands(all, parsed.name) : []),
    [all, parsed?.typing, parsed?.name]);
  // once the user is past the first space the name is settled: show that one
  // command's argument shape instead of a list the user has already chosen from
  const hint = parsed && !parsed.typing ? resolveCommand(all, parsed.name) ?? null : null;
  // a fresh keystroke means the previous run's output is stale
  useEffect(() => { setResult(null); }, [text]);
  // ...and a finished run does not stay forever: output is held long enough
  // to read, then the panel settles. The × and Esc close it sooner.
  useEffect(() => {
    if (!result) return;
    const t = setTimeout(() => setResult(null), RESULT_HOLD_MS);
    return () => clearTimeout(t);
  }, [result]);
  useEffect(() => { setSel(0); }, [parsed?.name, parsed?.typing]);

  const runNamed = (name: string, arg: string) => {
    setText('');
    setSending(true);
    setRunning(name);
    runCommand(name, arg, (next) => {
      setSending(false); setRunning(null); setResult(next);
    }, resolveCommand(all, name)?.timeout_s);
    inputRef.current?.focus();
  };

  // Typed text wins; a partial is the fallback. A DISMISSED partial is not a
  // fallback: Escape drops the words, so Enter on an apparently empty draft
  // must not send back the very guess the user just got rid of.
  const outgoing = text.trim() || (partial === dismissed ? '' : partial.trim());

  const send = () => {
    if (sending) return;
    if (isCommand && parsed) {
      // Enter on a name still being typed takes the highlighted row, so
      // the user never has to finish spelling one; past the space it runs what
      // the user wrote, and an unknown name comes back as the server's error
      // rather than being silently swallowed.
      const picked = parsed.typing ? matches[sel] : undefined;
      const name = picked?.name ?? parsed.name;
      if (!name) return;
      runNamed(name, parsed.arg);
      return;
    }
    if (!outgoing) return;
    setSending(true);
    sayTyped(outgoing, (ok) => {
      setSending(false);
      if (!ok) setText(outgoing);
      // ok: true carries no line back — reconciliation is Conversation's
      // job, matching the append against `pending.text` once it arrives.
    });
    setText('');
    setDismissed(partial);
    inputRef.current?.focus();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // The overlay is not text in the field, so there is nothing for Backspace
    // to delete — it dismisses the guess instead, same as Escape.
    if (showPartial && (e.key === 'Backspace' || e.key === 'Delete')) {
      e.preventDefault();
      setDismissed(partial);
      return;
    }
    if (isCommand && parsed?.typing && matches.length) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSel((i) => (i + 1) % matches.length);
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSel((i) => (i - 1 + matches.length) % matches.length);
        return;
      }
      if (e.key === 'Tab') {
        // completes the NAME and stops, so a command with arguments lands
        // the user on the argument rather than running on a default they didn't
        // choose (`/remote` has no default duration, by ruling)
        e.preventDefault();
        setText(`/${matches[sel]?.name ?? parsed.name} `);
        return;
      }
    }
  };

  // Enter sends and Shift+Enter adds a line — both through the key registry,
  // so both can be rebound, both scoped to this draft (with two mounted,
  // Enter sends only the one it was pressed in), and neither fires while an
  // IME is composing (the dispatcher ignores `isComposing` keys). On a
  // finger-driven device Enter is left alone to be a new line, as phone
  // keyboards treat it, and the send button is the way to send.
  useAction('conversation.send', () => { send(); }, { enabled: !touch, within: () => inputRef.current });
  useAction('conversation.newline', () => {
    const box = inputRef.current;
    if (!box) return false;
    const from = box.selectionStart ?? text.length;
    const to = box.selectionEnd ?? from;
    setText(`${text.slice(0, from)}\n${text.slice(to)}`);
    requestAnimationFrame(() => box.setSelectionRange(from + 1, from + 1));
  }, { within: () => inputRef.current });
  useAction('conversation.clear', () => {
    if (result || isCommand || running) {
      setResult(null);
      setRunning(null);
      setText('');
      return;
    }
    // Escape on a bare field is how you get rid of a partial that has stuck.
    if (showPartial) {
      setDismissed(partial);
      return;
    }
    return false; // nothing to clear: the key is not ours
  }, { within: () => inputRef.current });

  // The mirror carries the same words in the same box. A trailing space keeps
  // a final newline from collapsing, so the cell is as tall as the textarea
  // would need to be.
  const mirror = `${showPartial ? partial : text} `;

  return (
    <div className="flex min-w-0 flex-col gap-sm pb-sm" data-key-scope="conversation" data-find-skip>
      {(isCommand || result || running) && (
        <CommandMenu
          entries={matches}
          selected={sel}
          onPick={(c) => {
            // a click picks the name and leaves the caret on the argument
            // when there is one to give — the same stop Tab makes
            if (c.args) setText(`/${c.name} `);
            else runNamed(c.name, parsed?.arg ?? '');
            inputRef.current?.focus();
          }}
          onHover={setSel}
          result={result}
          hint={hint}
          running={running}
          onClose={() => { setResult(null); setRunning(null); }}
        />
      )}
      <div data-draft className="flex min-w-0 items-end gap-sm">
        {/* The box: bordered, raised, rounded. It sits at the bottom of the
            screen, so as the text wraps it grows upward and the transcript
            gives way; past 40% of the window it scrolls inside itself. */}
        <div
          data-draft-box
          className="grid max-h-[40dvh] min-h-[var(--control-h)] min-w-0 flex-1 cursor-text content-center overflow-y-auto rounded-md border border-control-edge bg-raised px-md py-xs text-fg"
          onClick={(e) => { if (e.target === e.currentTarget) inputRef.current?.focus(); }}
        >
          <div aria-hidden className={`${TEXT} pointer-events-none select-none ${showPartial ? '' : 'invisible'}`}
               style={showPartial ? { color: 'var(--you)' } : undefined}>
            {mirror}
            {showPartial && (
              <span
                className="ml-3xs inline-block h-3.5 w-[7px] align-middle"
                style={{ background: 'var(--you)', animation: 'vori-caret 1.1s step-end infinite' }}
              />
            )}
          </div>
          <textarea
            ref={inputRef}
            rows={1}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
            onPaste={(e) => {
              const files = Array.from(e.clipboardData?.files ?? []);
              if (files.length) {
                e.preventDefault();
                void sendFiles(files);
              }
            }}
            // the hint shows only while the draft is empty and never under
            // the dictation ghost, which would read through it; the field's
            // own caret is hidden while the ghost caret shows
            placeholder={showPartial || text ? '' : 'Say something, or type it.'}
            aria-label="message"
            disabled={!sayWired.wired}
            // the box carries the field's look; the global focus ring would
            // draw a second outline inside it
            style={{ caretColor: showPartial ? 'transparent' : 'var(--you)', outline: 'none' }}
            className={`${TEXT} resize-none overflow-hidden border-0 bg-transparent p-0 text-fg outline-none placeholder:text-fg-faint disabled:cursor-not-allowed`}
          />
        </div>
        <AttachButton
          size={ICON.control}
          className={`${OUTLINED_BTN} shrink-0 disabled:cursor-not-allowed disabled:text-fg-faint`}
        />
        {/* Always shown. On a finger-driven device it is the only way to send
            (Enter is a new line there); with a keyboard it is the same send. */}
        <PendingButton pending={sending}
          aria-label="send"
          disabled={!sayWired.wired || !outgoing}
          onClick={send}
          className={`${outgoing ? OUTLINED_ACTIVE : OUTLINED_BTN} shrink-0 disabled:cursor-not-allowed disabled:text-fg-faint`}
          style={outgoing ? { color: 'var(--accent)' } : undefined}
        >
          <Send size={ICON.control} />
        </PendingButton>
      </div>
    </div>
  );
}
