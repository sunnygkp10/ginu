import { Square, Send, X } from 'lucide-react';
import { Divider, ROW_RULE } from '../components/Divider';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAction } from '../keys/useAction';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import type { ConversationLine, IdeTab, ModelOption } from 'vori-types';
import { getHost, type ConfirmedPath, type SelectionRef, type StatusMsg } from '../app/host';
import { Button } from '../components/Button';
import { TextArea } from '../components/Field';
import { IconButton } from '../components/IconButton';
import { PaneHeader } from '../components/Header';
import { connection } from '../connection/connection';
import { InfoIcon } from '../infopanel/InfoIcon';
import { useLive } from '../store/live';
import { useAgents, useIde } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { candidatePaths } from './links';
import { ModelPicker } from './ModelPicker';
import { applyVscodeTheme } from './vscodeTheme';
import { IdeMarkdown } from './IdeMarkdown';
import { TabStrip } from './TabStrip';
import { overallState, tabState } from './tabState';
import { ICON } from '../components/icons'

/**
 * `/ide/:id` — one VS Code chat tab, drawn from the `ide` slice.
 *
 * It renders in the extension's panel with none of the app's chrome: no rail,
 * no voice bar. Bound to a tab *id* — if the id does not resolve the page
 * refuses and offers a new chat (decision 0035); it never rebinds to another
 * tab. The page is the bridge both ways (`vori-vscode/PROTOCOL.md`).
 */

export { overallState, tabState } from './tabState';

/** The chip's reference as the worker reads it: a path and a range, never
 *  the selected text — the worker opens the file itself. */
export function chipText(ref: SelectionRef): string {
  const range = ref.from === ref.to ? `${ref.from}` : `${ref.from}-${ref.to}`;
  return `[selection: ${ref.path}:${range}]`;
}

function baseName(p: string): string {
  return p.slice(p.lastIndexOf('/') + 1) || p;
}

function chipLabel(ref: SelectionRef): string {
  return `${baseName(ref.path)} ${ref.from === ref.to ? ref.from : `${ref.from}–${ref.to}`}`;
}

/** how often the page tells the engine its window is open */
export const HEARTBEAT_MS = 15_000;

type Resolved =
  | { phase: 'connecting' }
  | { phase: 'old' }
  | { phase: 'resolving' }
  | { phase: 'refused'; why: string }
  | { phase: 'ready' };

// ── lines ────────────────────────────────────────────────────────────────

function PathLink({ path, line, children }: { path: string; line: number | null; children: React.ReactNode }) {
  const host = getHost();
  return (
    <button
      type="button"
      onClick={() => host.openPath(path, line)}
      className="cursor-pointer text-accent-text underline decoration-dotted underline-offset-2 transition hover:decoration-solid"
    >
      {children}
    </button>
  );
}

/** Ginu turned a sub-agent away: one line, in the engine's own words. */
const REFUSAL = /^sub-agent refused:/i;

/** A sub-agent the chat started: one summary line, its detail folded away
 *  until asked for. With no detail there is nothing to fold, so it is plain. */
function SubagentRow({ line }: { line: ConversationLine }) {
  if (!line.detail) {
    return <div className="break-words font-mono text-label text-fg-muted" data-kind="subagent">{line.text}</div>;
  }
  return (
    <details className="group" data-kind="subagent">
      <summary className="cursor-pointer break-words font-mono text-label text-fg-muted transition hover:text-fg">
        {line.text}
      </summary>
      <div className={`mt-2xs whitespace-pre-wrap break-words pl-md text-label text-fg-muted ${ROW_RULE.start}`}>
        {line.detail}
      </div>
    </details>
  );
}

function Row({ line, confirmed }: { line: ConversationLine; confirmed: Map<string, ConfirmedPath> }) {
  const host = getHost();
  switch (line.kind) {
    case 'you': {
      // Spoken through Ginu's router: labelled, and struck through if the user
      // took it back ("no, that was for Ginu").
      const tag = line.withdrawn ? 'spoken · withdrawn' : line.via === 'voice' ? 'spoken' : null;
      return (
        <div
          className="self-end whitespace-pre-wrap break-words rounded-md bg-raised px-md py-sm text-body text-fg"
          data-kind="you"
          data-via={line.via}
        >
          <span className={line.withdrawn ? 'text-fg-faint line-through' : undefined}>{line.text}</span>
          {tag && <span className="ml-sm font-mono text-label text-fg-faint">{tag}</span>}
        </div>
      );
    }
    case 'claude':
      return (
        <div className="break-words text-body text-fg" data-kind="claude">
          <IdeMarkdown text={line.text} confirmed={confirmed} />
        </div>
      );
    case 'error':
      return <div className="break-words font-mono text-label text-error" data-kind="error">{line.text}</div>;
    case 'subagent':
      return <SubagentRow line={line} />;
    default: {
      if (REFUSAL.test(line.text)) {
        return <div className="break-words font-mono text-label text-fg-faint" data-kind="refusal">{line.text}</div>;
      }
      // tool, notice, and anything an engine invents later: quiet, mono.
      // An edit line carries the file and line; it links only where the host
      // can open one — never a path guessed from the text.
      const linked = line.path && host.canOpen;
      return (
        <div className="break-words font-mono text-label text-fg-muted" data-kind={line.kind}>
          {linked
            ? <PathLink path={line.path!} line={line.line ?? null}>{line.text}</PathLink>
            : line.text}
        </div>
      );
    }
  }
}

// ── the screen ───────────────────────────────────────────────────────────

export default function IdeScreen() {
  const { id = '' } = useParams();
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const host = getHost();
  const folder = search.get('folder') ?? '';
  const conn = useLive((s) => s.conn);
  const acts = useWiredStore((s) => s.acts);
  const tabs = useIde((s) => s.data.tabs);
  const agents = useAgents((s) => s.data.agents);
  const models = useIde((s) => s.data.models) ?? [];

  const [resolved, setResolved] = useState<Resolved>({ phase: 'connecting' });
  const [pending, setPending] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [chip, setChip] = useState<SelectionRef | null>(null);
  const [confirmed, setConfirmed] = useState<Map<string, ConfirmedPath>>(new Map());
  const composer = useRef<HTMLTextAreaElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const readySent = useRef(false);
  const themed = useRef(false);

  const goTo = useCallback((tab: string) => {
    navigate({ pathname: `/ide/${encodeURIComponent(tab)}`, search: window.location.search }, { replace: true });
  }, [navigate]);

  // Resolve the id against the engine. A refusal is the answer — no retry,
  // no rebind.
  useEffect(() => {
    if (conn !== 'live') {
      setResolved({ phase: 'connecting' });
      return;
    }
    if (acts && !acts.has('ide_open')) { setResolved({ phase: 'old' }); return; }
    if (!folder) { setResolved({ phase: 'refused', why: 'No folder was given for this chat.' }); return; }
    setResolved({ phase: 'resolving' });
    connection?.act('ide_open', id === 'new' ? { folder } : { folder, tab_id: id }, (ok, why, data) => {
      if (!ok) { setResolved({ phase: 'refused', why }); return; }
      const rows = (data as { tabs?: Array<{ id: string }> } | null)?.tabs ?? [];
      if (id === 'new') {
        if (rows[0]) goTo(rows[0].id); else setResolved({ phase: 'refused', why: 'Ginu could not start a chat here.' });
        return;
      }
      setResolved({ phase: 'ready' });
    });
  }, [conn, acts, folder, id, goTo]);

  const tab: IdeTab | undefined = resolved.phase === 'ready' ? tabs[id] : undefined;
  const lines = tab?.lines ?? [];

  // The host learns the page is live once the socket has said hello.
  useEffect(() => {
    if (resolved.phase !== 'ready' || readySent.current) return;
    readySent.current = true;
    host.ready([...(acts ?? [])]);
  }, [resolved.phase, acts, host]);

  // This window is still here. The engine closes a folder's chats once no
  // window has said so for a while (a closed or crashed editor says
  // nothing); going away on purpose says so at once.
  const win = search.get('win') ?? '';
  useEffect(() => {
    if (resolved.phase !== 'ready' || !win || !folder || !acts?.has('ide_alive')) return;
    const beat = () => connection?.act('ide_alive', { win, folder }, () => {});
    beat();
    const t = setInterval(beat, HEARTBEAT_MS);
    const bye = () => { connection?.act('ide_detach', { win }, () => {}); };
    window.addEventListener('pagehide', bye);
    return () => { clearInterval(t); window.removeEventListener('pagehide', bye); };
  }, [resolved.phase, win, folder, acts]);

  // The status dot, the remembered front tab, the URI handler's tab list.
  const folderTabs = useMemo(
    () => Object.values(tabs).filter((t) => !folder || t.folder === folder),
    [tabs, folder]);
  const statusKey = useRef('');
  useEffect(() => {
    if (resolved.phase !== 'ready') return;
    const list = folderTabs.map((t) => ({ id: t.id, title: t.title, state: tabState(t.status) }));
    const msg: StatusMsg = { state: overallState(list), tabs: list, front: tab ? id : null };
    const key = JSON.stringify(msg);
    if (key === statusKey.current) return;
    statusKey.current = key;
    host.status(msg);
  }, [resolved.phase, folderTabs, tab, id, host]);

  // Focus for the router (design §4.2): the window's focus as the host
  // stamps it, and the tab in front when it changes. Only a resolved tab is
  // ever named; the tab strip's own switch re-reports with the page's clock
  // (same machine as the host's).
  const windowFocused = useRef(false);
  const reportFocus = useCallback((focused: boolean, ts: number) => {
    // An older engine has no such act; saying nothing is the tolerant answer.
    if (resolved.phase !== 'ready' || !acts?.has('ide_focus')) return;
    connection?.act('ide_focus', { focused, tab: id, ts }, () => {});
  }, [resolved.phase, id, acts]);
  useEffect(() => {
    if (resolved.phase === 'ready' && windowFocused.current) reportFocus(true, Date.now());
  }, [resolved.phase, id, reportFocus]);

  // Host → page.
  useEffect(() => host.subscribe((e) => {
    if (e.type === 'focus') {
      windowFocused.current = e.focused;
      reportFocus(e.focused, e.ts);
    } else if (e.type === 'selection') {
      setChip(e.selection.ref);
      if (e.selection.ask) composer.current?.focus();
    } else if (e.type === 'vars') {
      themed.current = true;
      applyVscodeTheme(document.documentElement, e.vars, e.kind);
    } else if ((e.type === 'theme' || e.type === 'hello') && !themed.current) {
      // Only until VS Code's own variables arrive; after that they win.
      const t = e.type === 'hello' ? e.hello.theme : e.theme;
      document.documentElement.dataset.theme = t === 'light' || t === 'high-contrast-light' ? 'light-iris' : 'dark-iris';
    } else if (e.type === 'showTab') {
      if (tabs[e.tab]) goTo(e.tab);
    }
  }), [host, tabs, goTo, reportFocus]);

  // Inline code in replies is a question for the host, not a guess. Each
  // path is asked once: a "no" stays a "no" and the code stays plain.
  const candidates = useMemo(
    () => candidatePaths(lines.filter((l) => l.kind === 'claude').map((l) => l.text)), [lines]);
  const asked = useRef(new Set<string>());
  useEffect(() => {
    if (!host.canOpen) return;
    const fresh = candidates.filter((p) => !asked.current.has(p));
    if (fresh.length === 0) return;
    fresh.forEach((p) => asked.current.add(p));
    void host.confirmPaths(fresh).then((hits) => {
      if (hits.length === 0) return;
      setConfirmed((prev) => {
        const next = new Map(prev);
        for (const h of hits) next.set(h.path, h);
        return next;
      });
    });
  }, [candidates, host]);

  useEffect(() => { bottom.current?.scrollIntoView?.({ block: 'end' }); }, [lines.length, pending]);

  const busy = tab ? tabState(tab.status) === 'busy' : false;

  const send = () => {
    const body = draft.trim();
    if (!body || !tab || pending !== null) return;
    const text = chip ? `${chipText(chip)}\n${body}` : body;
    setPending(body);
    setFailed(null);
    setDraft('');
    connection?.act('ide_say', { tab_id: id, text }, (ok, why) => {
      setPending(null);
      if (!ok) { setDraft(body); setFailed(why || 'Ginu did not take that.'); }
    });
  };
  // Send and newline go through the key registry (rebindable). Newline is
  // inserted here rather than left to the textarea, so rebinding it takes
  // effect; with the action unbound the textarea's own Shift+Enter still works.
  useAction('conversation.send', () => { send(); }, { within: () => composer.current });
  useAction('conversation.newline', () => {
    const box = composer.current;
    if (!box) return false;
    const from = box.selectionStart ?? draft.length;
    const to = box.selectionEnd ?? from;
    setDraft(`${draft.slice(0, from)}\n${draft.slice(to)}`);
    requestAnimationFrame(() => box.setSelectionRange(from + 1, from + 1));
  }, { within: () => composer.current });
  const stop = () => { connection?.act('ide_interrupt', { tab_id: id }); };

  // The team strip: live lanes this folder's chats started.
  const team = useMemo(() => {
    const mine = new Set(folderTabs.map((t) => `ide:${t.id}`));
    return Object.values(agents).filter((a) => a.origin && mine.has(a.origin)
      && !['finished', 'failed', 'cancelled', 'done'].includes(a.status));
  }, [agents, folderTabs]);

  const newChat = (model?: string) => {
    connection?.act('ide_new_tab', model ? { folder, model } : { folder }, (ok, _why, data) => {
      const row = (data as { tab?: { id: string } } | null)?.tab;
      if (ok && row) goTo(row.id);
    });
  };
  const newChatOn = (o: ModelOption) => newChat(o.model);
  const closed = (_id: string, next: string | null) => { if (next) goTo(next); else newChat(); };
  const started = lines.some((l) => l.kind === 'you');

  if (resolved.phase !== 'ready' || !tab) {
    return <Notice phase={resolved} missing={resolved.phase === 'ready'} onNew={() => newChat()} canNew={!!folder} />;
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-bg text-fg">
      <PaneHeader info={<InfoIcon surface="vscode-chat" />}>
        <TabStrip tabs={folderTabs} front={id} onSelect={goTo} onNew={() => newChat()} onClosed={closed} />
      </PaneHeader>

      <div className="flex min-h-0 flex-1 flex-col gap-md overflow-y-auto px-md py-md" data-testid="ide-lines">
        {lines.length === 0 && !pending && (
          <span className="text-body text-fg-faint">Ask about the code open in this window.</span>
        )}
        {lines.map((l, i) => <Row key={i} line={l} confirmed={confirmed} />)}
        {pending !== null && (
          <div className="self-end whitespace-pre-wrap break-words rounded-md bg-raised px-md py-sm text-body text-fg-muted">
            {pending} <span className="font-mono text-label text-fg-faint">sending</span>
          </div>
        )}
        {(tab.pending ?? []).map((p, i) => (
          <div
            key={`voice-${i}`}
            className="self-end whitespace-pre-wrap break-words rounded-md border border-dashed border-line px-md py-sm text-body text-fg-muted"
            data-testid="ide-voice-pending"
          >
            {p} <span className="font-mono text-label text-fg-faint">spoken · after this turn</span>
          </div>
        ))}
        <div ref={bottom} />
      </div>

      {team.length > 0 && (
        <>
        <Divider placement="row" />
        <div className="flex shrink-0 flex-wrap items-center gap-x-md gap-y-2xs px-md py-xs text-label text-fg-muted" data-testid="ide-team">
          <span className="font-mono uppercase text-fg-faint">Team</span>
          {team.map((a) => (
            <button
              key={a.label}
              type="button"
              onClick={() => host.openVori(`/tasks?task=${encodeURIComponent(a.label)}`)}
              className="cursor-pointer truncate transition hover:text-fg"
              title="Open on the board"
            >
              {a.title || a.label} · {a.status}
            </button>
          ))}
        </div>
        </>
      )}

      <Divider placement="row" />
      <div className="flex shrink-0 flex-col gap-sm px-md py-sm" data-key-scope="conversation">
        {chip && (
          <div className="flex w-fit max-w-full items-center gap-2xs rounded-sm bg-raised px-sm py-3xs font-mono text-label text-fg-muted" data-testid="ide-chip">
            <span className="truncate">{chipLabel(chip)}</span>
            <button type="button" aria-label="remove selection" onClick={() => setChip(null)} className="text-fg-faint transition hover:text-fg">
              <X size={ICON.micro} />
            </button>
          </div>
        )}
        {failed && <span role="alert" className="text-label text-error">{failed}</span>}
        <div className="flex items-end gap-sm">
          <TextArea
            ref={composer}
            value={draft}
            rows={2}
            placeholder="Message Ginu"
            aria-label="Message Ginu"
            onChange={(e) => setDraft(e.target.value)}
            className="flex-1 resize-none"
          />
          {busy && (
            <IconButton variant="secondary" label="Stop" onClick={stop}><Square size={ICON.inline} /></IconButton>
          )}
          <IconButton variant="primary" label="Send" disabled={!draft.trim() || pending !== null} onClick={send}>
            <Send size={ICON.inline} />
          </IconButton>
        </div>
        <div className="flex items-center gap-sm font-mono text-label text-fg-faint" data-testid="ide-footer">
          <span className="min-w-0 flex-1 truncate" title={tab.folder}>{baseName(tab.folder)}</span>
          {tab.touching.length > 0 && (
            <span>editing {tab.touching.length} file{tab.touching.length === 1 ? '' : 's'}</span>
          )}
          <ModelPicker tab={tab} options={models} started={started} onNewChat={newChatOn} />
        </div>
      </div>
    </div>
  );
}

function Notice({ phase, missing, onNew, canNew }: {
  phase: Resolved; missing: boolean; onNew: () => void; canNew: boolean;
}) {
  let text = 'Connecting to Ginu…';
  let offer = false;
  if (phase.phase === 'old') text = 'This Ginu is too old for VS Code chats. Update Ginu, then reopen this panel.';
  else if (phase.phase === 'refused') { text = phase.why; offer = true; }
  else if (missing) { text = 'This chat is no longer open.'; offer = true; }
  return (
    <div role="status" className="flex h-full flex-col items-center justify-center gap-md bg-bg p-2xl text-center text-fg">
      <span className="max-w-sm text-body text-fg-muted">{text}</span>
      {offer && canNew && <Button variant="primary" onClick={onNew}>Start a new chat</Button>}
    </div>
  );
}
