/** Settings › Engine › Rules: each
 * engine's runtime rules — learned from your corrections, the shipped
 * starter, or your own — appended to the main brain's prompt from the next
 * new conversation. View, edit, delete, add. The guard and the cap live on
 * the server; this only relays their refusal in words. */
import { InlineAlert } from '../../components/InlineAlert';
import { Pencil, Plus, Trash2 } from 'lucide-react';
import { LoadingLine } from '../../components/Loaders';
import { useCallback, useEffect, useState } from 'react';
import { NotWired } from '../../components/NotWired';
import { Button } from '../../components/Button';
import { Dropdown } from '../../components/Dropdown';
import { TextField } from '../../components/Field';
import { connection } from '../../connection/connection';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'

export const RULES_QUERY = 'runtime_prompt.rules';

interface Rule { id: string; text: string; source: 'seed' | 'dreamer' | 'user'; active: boolean; refused: string }
interface EngineRules { engine: string; label: string; tokens: number; cap: number; rules: Rule[] }
interface RulesReply { cap: number; live: string; engines: EngineRules[] }

const SOURCE_LABEL: Record<Rule['source'], string> = { seed: 'starter', dreamer: 'learned', user: 'yours' };

function RuleEditor({ initial, label, onSave, onCancel }: {
  initial: string; label: string; onSave: (text: string, done: (why: string | null) => void) => void; onCancel?: () => void;
}) {
  const [draft, setDraft] = useState(initial);
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const submit = () => {
    if (pending || !draft.trim()) return;
    setPending(true);
    setNote(null);
    onSave(draft.trim(), (why) => { setPending(false); if (why) setNote(why); else if (!onCancel) setDraft(''); });
  };
  return <form className="flex flex-col gap-sm" onSubmit={(event) => { event.preventDefault(); submit(); }}>
    <TextField aria-label={label} value={draft} maxLength={280} disabled={pending} autoFocus={Boolean(onCancel)}
      placeholder="e.g. Hand multi-step coding jobs to the team and keep talking."
      onChange={(event) => setDraft(event.target.value)}
      onKeyDown={(event) => { if (event.key === 'Escape' && onCancel && !pending) onCancel(); }}
      size="touch" />
    <div className="flex flex-wrap items-center gap-sm">
      <Button pending={pending} type="submit" disabled={pending || !draft.trim()} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm">
        {pending ? 'saving…' : onCancel ? 'save' : <><Plus size={ICON.inline} aria-hidden="true" />add rule</>}
      </Button>
      {onCancel && <Button type="button" disabled={pending} onClick={onCancel} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">cancel</Button>}
    </div>
    {note && <InlineAlert tone="error" bare>{note}</InlineAlert>}
  </form>;
}

function RuleRow({ engine, rule, refresh }: { engine: string; rule: Rule; refresh: () => void }) {
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const inactive = rule.refused || (!rule.active ? 'over the cap — not in the prompt' : '');
  if (editing) {
    return <li className="engine-runtime-row">
      <span className="text-body text-fg-muted">{SOURCE_LABEL[rule.source]}</span>
      <RuleEditor initial={rule.text} label="edit rule" onCancel={() => setEditing(false)}
        onSave={(text, done) => connection.act('runtime_rule_save', { engine, id: rule.id, text }, (ok, why) => {
          done(ok ? null : why || 'Could not save this rule. Try again.');
          if (ok) { setEditing(false); refresh(); }
        })} />
    </li>;
  }
  return <li className="engine-runtime-row">
    <span className="text-body text-fg-muted">{SOURCE_LABEL[rule.source]}</span>
    <div className="flex min-w-0 flex-col gap-sm">
      <p className={`text-body ${inactive ? 'text-fg-muted line-through' : 'text-fg'}`}>{rule.text}</p>
      {inactive && <InlineAlert tone="error" bare>{inactive}</InlineAlert>}
      <div className="flex flex-wrap gap-sm">
        <Button type="button" onClick={() => { setNote(null); setEditing(true); }} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">
          <Pencil size={ICON.inline} aria-hidden="true" />edit
        </Button>
        <Button pending={deleting} disabled={deleting} aria-label={`delete rule: ${rule.text}`}
          onClick={() => {
            setDeleting(true);
            setNote(null);
            connection.act('runtime_rule_delete', { engine, id: rule.id }, (ok, why) => {
              setDeleting(false);
              if (ok) refresh(); else setNote(why || 'Could not delete this rule. Try again.');
            });
          }} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">
          <Trash2 size={ICON.inline} aria-hidden="true" />{deleting ? 'deleting…' : 'delete'}
        </Button>
      </div>
      {note && <InlineAlert tone="error" bare>{note}</InlineAlert>}
    </div>
  </li>;
}

export function EngineRules() {
  const wired = useWired({ queries: [RULES_QUERY], acts: ['runtime_rule_save', 'runtime_rule_delete'] });
  const [data, setData] = useState<RulesReply | null>(null);
  const [failed, setFailed] = useState(false);
  const [engine, setEngine] = useState('');
  const refresh = useCallback(() => {
    connection.query<RulesReply>(RULES_QUERY).then((reply) => { setData(reply); setFailed(false); })
      .catch(() => setFailed(true));
  }, []);
  useEffect(() => { if (wired.wired) refresh(); }, [wired.wired, refresh]);
  if (!wired.wired) return <NotWired what="runtime rules" />;
  if (failed) return <InlineAlert tone="error" bare>Could not load the rules. Try again.</InlineAlert>;
  if (!data) return <LoadingLine />;
  const current = data.engines.find((e) => e.engine === (engine || data.live)) ?? data.engines[0];
  if (!current) return null;
  return <div className="flex flex-col gap-lg">
    <div className="flex flex-wrap items-center justify-between gap-md">
      <Dropdown aria-label="engine" value={current.engine} onChange={setEngine} size="touch"
        options={data.engines.map((e) => ({ value: e.engine, label: `${e.label}${e.engine === data.live ? ' (running)' : ''}` }))} />
      <span aria-label="rule budget" className={`font-mono text-body ${current.tokens > current.cap * 0.9 ? 'text-error' : 'text-fg-muted'}`}>
        {current.tokens} / {current.cap} tokens
      </span>
    </div>
    {current.rules.length === 0
      ? <p className="text-body text-fg-muted">No rules for {current.label} yet. Correct it the same way twice and one is learned here.</p>
      : <ul className="engine-runtime-list">{current.rules.map((rule) =>
        <RuleRow key={rule.id} engine={current.engine} rule={rule} refresh={refresh} />)}</ul>}
    <RuleEditor key={current.engine} initial="" label={`new rule for ${current.label}`}
      onSave={(text, done) => connection.act('runtime_rule_save', { engine: current.engine, text }, (ok, why) => {
        done(ok ? null : why || 'Could not add this rule. Try again.');
        if (ok) refresh();
      })} />
  </div>;
}
