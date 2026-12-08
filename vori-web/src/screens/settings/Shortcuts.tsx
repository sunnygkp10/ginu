/**
 * Settings > Shortcuts: every key the app listens for, and where to change it.
 * The list comes from the local key registry (src/keys), never from the
 * server, so it cannot blank; the server only stores what was changed.
 */
import { InlineAlert } from '../../components/InlineAlert';
import { Pencil, RotateCcw } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { inDesktopShell } from '../../app/desktop';
import { Button } from '../../components/Button';
import { SearchField } from '../../components/Field';
import { IconButton } from '../../components/IconButton';
import { EmptyState } from '../../components/EmptyState';
import { NotWired } from '../../components/NotWired';
import { connection } from '../../connection/connection';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { displayChord, detectPlatform, type Platform } from '../../keys/chord';
import { checkBinding, effectiveBindings, type Refusal, type Verdict } from '../../keys/conflicts';
import { dispatcher } from '../../keys/dispatch';
import { listedActions, getAction, type ActionRow, type Scope } from '../../keys/registry';
import { useChordCapture } from '../../keys/useChordCapture';
import { useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { GroupPage } from './shared';
import { ICON } from '../../components/icons'
import './shortcuts.css';

const PLATFORM_NAME: Record<Platform, string> = { mac: 'macOS', win: 'Windows', linux: 'Linux' };
const GROUPS = ['Everywhere', 'App', 'Conversation', 'Machine feed', 'Terminal', 'Video player'] as const;
const GROUP_OF: Record<Scope, (typeof GROUPS)[number]> = {
  global: 'Everywhere', app: 'App', overlay: 'App', finder: 'App',
  conversation: 'Conversation', feed: 'Machine feed', terminal: 'Terminal', player: 'Video player',
};
const SCOPE_NAME: Record<Scope, string> = {
  global: 'everywhere', app: 'the app', overlay: 'open panels', finder: 'find',
  conversation: 'the conversation', feed: 'the machine feed', terminal: 'the terminal',
  player: 'the video player',
};

/** Whether this row's binding can be changed here and take effect. The OS-wide
 *  hotkey is registered by the desktop shell and cannot be re-registered from
 *  the page yet, so it is shown, not offered for editing. */
function editable(row: ActionRow): boolean {
  return row.rebind !== 'fixed' && row.kind !== 'os-wide';
}

function desktopOnly(row: ActionRow): boolean {
  return row.kind === 'os-wide' || row.kind === 'native-menu';
}

function refusalText(r: Refusal, platform: Platform): string {
  switch (r.kind) {
    case 'invalid': return 'That is not a key combination Ginu can use.';
    case 'unknown-action': return 'That shortcut no longer exists.';
    case 'fixed': return 'This shortcut is fixed.';
    case 'guard': return `This one can only be: ${r.allowed.map((c) => displayChord(c, platform)).join(', ')}.`;
    case 'reserved': return `Your system keeps this key for ${r.why}.`;
    case 'bare-key': return `Add ${platform === 'mac' ? 'Cmd or Ctrl' : 'Ctrl or Alt'}: a bare key would fire while you type.`;
    case 'protected-terminal': return 'That key has to reach the shell, so it cannot be a shortcut here.';
    case 'conflict': return `Already used by “${r.withLabel}” in ${SCOPE_NAME[r.withScope]}.`;
  }
}

function act(name: 'set_keybinding' | 'reset_keybinding' | 'reset_all_keybindings', params: Record<string, unknown>): Promise<{ ok: boolean; why: string }> {
  return new Promise((resolve) => {
    if (!connection) { resolve({ ok: false, why: 'Not connected.' }); return; }
    (connection.act as (n: string, p: Record<string, unknown>, cb: (ok: boolean, why: string) => void) => void)(
      name, params, (ok, why) => resolve({ ok, why: why || '' }));
  });
}

type Edit = { id: string; chord?: string | null };

export function ShortcutsGroup() {
  const platform = dispatcher.platform ?? detectPlatform();
  const { wired } = useWired({ acts: ['set_keybinding', 'reset_keybinding', 'reset_all_keybindings'] });
  const stored = useSettings((s) => s.data.keybindings);
  const [query, setQuery] = useState('');
  const [edit, setEdit] = useState<Edit | null>(null);
  const [problem, setProblem] = useState('');
  const [confirmAll, setConfirmAll] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const desktop = inDesktopShell();

  const { bindings, dropped } = useMemo(() => effectiveBindings(platform, stored?.overrides), [platform, stored?.overrides]);
  const unresolved = new Set([...dropped, ...(stored?.dropped ?? [])]).size;
  // A browser tab never receives these keys (the desktop shell owns them), so it does not list them.
  const rows = useMemo(() => listedActions(platform).filter((row) => desktop || !desktopOnly(row)), [platform, desktop]);
  const shown = (row: ActionRow) => {
    const chord = bindings[row.id];
    return chord ? displayChord(chord, platform) : 'Unbound';
  };
  const filtered = rows.filter((row) => {
    const q = query.trim().toLowerCase();
    return !q || row.label.toLowerCase().includes(q) || shown(row).toLowerCase().includes(q);
  });
  const customised = (id: string) => stored?.overrides?.[id] !== undefined && Object.prototype.hasOwnProperty.call(stored.overrides[id], platform);

  const editing = edit ? getAction(edit.id) : undefined;
  const capturing = !!edit && edit.chord === undefined;
  const held = useChordCapture(capturing, platform, {
    chord: (chord) => setEdit((e) => (e ? { ...e, chord } : e)),
    clear: () => setEdit((e) => (e ? { ...e, chord: null } : e)),
    cancel: () => finish(),
  });

  const verdict: Verdict | null = edit && edit.chord !== undefined
    ? (edit.chord === null ? { ok: true, warnings: [] } : checkBinding(edit.id, edit.chord, platform, bindings, { web: !desktop }))
    : null;

  function finish() {
    const id = edit?.id;
    setEdit(null);
    setProblem('');
    requestAnimationFrame(() => root.current?.querySelector<HTMLElement>(`[data-edit="${id}"]`)?.focus());
  }

  async function save() {
    if (!edit || edit.chord === undefined || !verdict?.ok) return;
    const result = await act('set_keybinding', { id: edit.id, platform, chord: edit.chord });
    if (result.ok) finish(); else setProblem(result.why || 'Ginu did not save that shortcut.');
  }

  async function swap() {
    if (!edit || edit.chord === undefined || !verdict || verdict.ok || verdict.refusal.kind !== 'conflict') return;
    const taken = await act('set_keybinding', { id: verdict.refusal.withId, platform, chord: null });
    if (!taken.ok) { setProblem(taken.why || 'Ginu could not free that shortcut.'); return; }
    const result = await act('set_keybinding', { id: edit.id, platform, chord: edit.chord });
    if (result.ok) finish(); else setProblem(result.why || 'Ginu did not save that shortcut.');
  }

  async function reset(id: string) {
    const result = await act('reset_keybinding', { id });
    if (!result.ok) setProblem(result.why || 'Ginu did not reset that shortcut.');
  }

  async function resetAll() {
    const result = await act('reset_all_keybindings', {});
    setConfirmAll(false);
    if (!result.ok) setProblem(result.why || 'Ginu did not reset the shortcuts.');
  }

  // a pending edit on a row that disappeared (the server refreshed, a search narrowed it) ends cleanly
  useEffect(() => { if (edit && !getAction(edit.id)) setEdit(null); }, [edit]);

  return (
    <GroupPage icon={<InfoIcon surface="shortcuts" />}
               description={`Defaults for ${PLATFORM_NAME[platform]}. Changes are kept for this kind of computer.`}>
      <div className="shortcuts-screen" ref={root}>
        {!wired && <NotWired what="changing shortcuts" />}
        {unresolved > 0 && (
          <InlineAlert tone="info">
            {unresolved === 1 ? 'One saved shortcut' : `${unresolved} saved shortcuts`} no longer exist and {unresolved === 1 ? 'was' : 'were'} ignored.
          </InlineAlert>
        )}
        <div className="shortcuts-tools">
          <SearchField type="search" value={query} onChange={(e) => setQuery(e.target.value)}
            aria-label="Search shortcuts" placeholder="Search shortcuts"
            size="touch" className="min-w-0 flex-[1_1_200px]" />
          {confirmAll ? (
            <span className="shortcuts-confirm text-body text-fg-muted">
              Reset every shortcut?
              <Button size="compact" variant="danger" onClick={resetAll}>Reset all</Button>
              <Button size="compact" variant="ghost" onClick={() => setConfirmAll(false)}>Keep</Button>
            </span>
          ) : (
            <Button size="compact" variant="secondary" disabled={!wired || !Object.keys(stored?.overrides ?? {}).length}
              onClick={() => setConfirmAll(true)}>Reset all</Button>
          )}
        </div>
        {problem && <p role="alert" className="shortcuts-problem text-body">{problem}</p>}
        {GROUPS.map((group) => {
          const inGroup = filtered.filter((row) => GROUP_OF[row.scopes[0]] === group);
          if (!inGroup.length) return null;
          return (
            <section key={group} aria-label={group} className="space-y-sm">
              <h3 className="font-mono text-label font-semibold uppercase text-fg-faint">{group}</h3>
              <ul className="shortcuts-list">
                {inGroup.map((row) => {
                  const mine = edit?.id === row.id;
                  const can = editable(row) && wired;
                  const note = row.rebind === 'fixed' ? 'Fixed'
                    : row.kind === 'os-wide' ? 'Cannot be changed yet'
                    : customised(row.id) ? (bindings[row.id] ? 'Customised' : 'Unbound') : 'Default';
                  return (
                    <li key={row.id} className="shortcuts-row" data-state={mine ? 'editing' : undefined}>
                      <div className="shortcuts-label">
                        <span className="text-body text-fg">{row.label}</span>
                        <span className="text-label text-fg-faint">{note}</span>
                      </div>
                      <kbd className="shortcuts-key font-mono text-body text-fg" aria-label={`${row.label} shortcut`}>{shown(row)}</kbd>
                      <div className="shortcuts-actions">
                        {editable(row) && (
                          <IconButton variant="ghost" data-edit={row.id} disabled={!can || (!!edit && !mine)}
                            label={`Edit ${row.label}`} onClick={() => { setProblem(''); setEdit({ id: row.id }); }}>
                            <Pencil size={ICON.inline} />
                          </IconButton>
                        )}
                        {customised(row.id) && (
                          <IconButton variant="ghost" disabled={!wired || !!edit}
                            label={`Reset ${row.label}`} onClick={() => reset(row.id)}>
                            <RotateCcw size={ICON.inline} />
                          </IconButton>
                        )}
                      </div>
                      {mine && editing && (
                        <div className="shortcuts-edit">
                          {edit.chord === undefined ? (
                            <p role="status" className="text-body text-fg">
                              Press the new shortcut{held.length ? ` — ${held.join('+')}…` : ''}. Esc cancels; Backspace removes it.
                            </p>
                          ) : (
                            <p role="status" className="text-body text-fg">
                              {edit.chord === null ? 'Remove this shortcut' : <>New shortcut <kbd className="shortcuts-key font-mono text-body">{displayChord(edit.chord, platform)}</kbd></>}
                            </p>
                          )}
                          {verdict && !verdict.ok && (
                            <p role="alert" className="shortcuts-problem text-body">{refusalText(verdict.refusal, platform)}</p>
                          )}
                          {verdict?.ok && verdict.warnings.map((w) => (
                            <p key={w.kind} className="text-body text-fg-muted">{w.why.charAt(0).toUpperCase() + w.why.slice(1)}.</p>
                          ))}
                          <div className="shortcuts-edit-actions">
                            <Button size="compact" variant="primary" disabled={!verdict?.ok} onClick={save}>Save</Button>
                            {verdict && !verdict.ok && verdict.refusal.kind === 'conflict' && verdict.refusal.swappable && (
                              <Button size="compact" variant="secondary" onClick={swap}>Take it from “{verdict.refusal.withLabel}”</Button>
                            )}
                            {edit.chord !== undefined && (
                              <Button size="compact" variant="ghost" onClick={() => setEdit({ id: edit.id })}>Record again</Button>
                            )}
                            <Button size="compact" variant="ghost" onClick={finish}>Cancel</Button>
                          </div>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </section>
          );
        })}
        {!filtered.length && (
          <EmptyState role="status" heading="No shortcuts match" description={`Nothing here matches “${query}”.`} />
        )}
      </div>
    </GroupPage>
  );
}
