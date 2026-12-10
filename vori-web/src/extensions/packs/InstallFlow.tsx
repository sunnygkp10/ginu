import { InlineAlert } from '../../components/InlineAlert';
import { TextArea, TextField } from '../../components/Field';
import { Presence } from '../../components/Presence';
/**
 * The install flow (packsui, task 32) — the overview's and Settings ›
 * Packs' "install pack" button. Three doors onto the same `PackDoc`, per
 * the settings-page spec ("three install doors"): a file, a pasted bundle,
 * or a URL vori fetches — all three end up as parsed JSON handed to the
 * one `ext.pack_install_plan`/`ext.pack_install` path (`installcore`, task
 * 29) exactly the way task 12/17's install doors for agents/skills funnel
 * into their own single CRUD path. A URL fetch is done in the browser
 * (there is no server-side fetch for packs — unlike a definition install,
 * a pack's `doc` is already a plain JSON value the browser can read for
 * itself), and the fetched/typed URL is stamped onto `doc.source` when the
 * bundle didn't already carry one, matching what `install_pack` reads for
 * the receipt's provenance.
 *
 * Preview and collision-walking are unchanged: `ext.pack_install_plan`,
 * then any collision walked one at a time using the SAME `Choice`
 * component the live conversation's scratchpad already renders questions
 * with (`../../scratchpad/renderers`) — not a second question UI. On the
 * first collision of a multi-item install, an extra "and do the same for
 * the rest" option arms a bulk answer: the next real answer picked is
 * recorded as `resolutions["*"]` (install.py's own bulk key) instead of
 * just this one item's, and the flow skips straight to installing rather
 * than asking about every other collision.
 *
 * A pack that can run shell commands shows every one of them first, and
 * nothing is installed until that list is accepted. What runs them still
 * arrives switched off (install.py `_switch_off`).
 */
import { useEffect, useState } from 'react';
import type { ChangeEvent } from 'react';
import { connection } from '../../connection/connection';
import { useLive } from '../../store/live';
import { Dialog } from '../../components/Dialog';
import { Segmented } from '../../components/Segmented';
import { Button } from '../../components/Button';
import { Choice, ComponentRenderer } from '../../scratchpad/renderers';
import type { ChoiceComponent, DiffComponent } from 'vori-types';
import { ALL_KEY } from './types';
import type { InstallPlan, InstallPlanRow, PackDoc } from './types';
import { ROW_RULE } from '../../components/Divider';

type Door = 'file' | 'paste' | 'url';

type Stage =
  | { kind: 'pick' }
  | { kind: 'planning' }
  | { kind: 'review'; doc: PackDoc; plan: InstallPlan }
  | { kind: 'asking'; doc: PackDoc; plan: InstallPlan; queue: InstallPlanRow[]; index: number;
      resolutions: Record<string, string>; bulkArmed: boolean }
  | { kind: 'installing' }
  | { kind: 'done'; summary: string }
  | { kind: 'error'; message: string };

function callCommand(name: string, params: Record<string, unknown>,
                      cb: (ok: boolean, why: string, data: unknown) => void): void {
  connection.command(name, params, cb);
}

const DOORS: Door[] = ['file', 'paste', 'url'];
const DOOR_LABEL: Record<Door, string> = { file: 'file', paste: 'paste', url: 'url' };

export function InstallFlow({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [stage, setStage] = useState<Stage>({ kind: 'pick' });
  const [door, setDoor] = useState<Door>('file');
  const [pasted, setPasted] = useState('');
  const [url, setUrl] = useState('');
  const busy = stage.kind === 'planning' || stage.kind === 'installing';
  useEffect(() => { if (open) { setStage({ kind: 'pick' }); setPasted(''); setUrl(''); } }, [open]);


  const reset = () => { setStage({ kind: 'pick' }); setPasted(''); setUrl(''); };
  const closeAndReset = () => { onClose(); };

  const planFrom = (text: string, sourceUrl: string, badLabel: string) => {
    let doc: PackDoc;
    try {
      doc = JSON.parse(text);
    } catch {
      setStage({ kind: 'error', message: `${badLabel} is not valid JSON` });
      return;
    }
    if (sourceUrl && !doc.source) doc.source = sourceUrl;
    callCommand('ext.pack_install_plan', { doc }, (ok, why, data) => {
      if (!ok) {
        setStage({ kind: 'error', message: why || 'the plan could not be read' });
        return;
      }
      const plan = data as InstallPlan;
      if (plan.rows.some((r) => r.runs?.length)) setStage({ kind: 'review', doc, plan });
      else proceed(doc, plan);
    });
  };

  const proceed = (doc: PackDoc, plan: InstallPlan) => {
    const queue = plan.rows.filter((r) => r.asks);
    if (queue.length === 0) {
      runInstall(doc, {});
      return;
    }
    setStage({ kind: 'asking', doc, plan, queue, index: 0, resolutions: {}, bulkArmed: false });
  };

  const handleFile = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setStage({ kind: 'planning' });
    file.text().then((text) => planFrom(text, '', file.name));
  };

  const handlePaste = () => {
    if (!pasted.trim()) return;
    setStage({ kind: 'planning' });
    planFrom(pasted, '', 'the pasted text');
  };

  const handleUrl = () => {
    const target = url.trim();
    if (!target) return;
    setStage({ kind: 'planning' });
    fetch(target)
      .then((r) => {
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        return r.text();
      })
      .then((text) => planFrom(text, target, target))
      .catch((e: Error) => setStage({
        kind: 'error', message: `couldn't fetch ${target} — ${e.message || 'network error'}`,
      }));
  };

  const runInstall = (doc: PackDoc, resolutions: Record<string, string>) => {
    setStage({ kind: 'installing' });
    callCommand('ext.pack_install', { doc, resolutions }, (ok, why, data) => {
      if (!ok) {
        setStage({ kind: 'error', message: why || 'install failed' });
        return;
      }
      const result = data as { pack: { summary?: string; items: unknown[] } };
      const summary = result.pack.summary || `installed ${result.pack.items.length} item(s)`;
      useLive.getState().toast(summary);
      setStage({ kind: 'done', summary });
    });
  };

  const answer = (id: string) => {
    if (stage.kind !== 'asking') return;
    const row = stage.queue[stage.index];

    if (id === ALL_KEY) {
      setStage({ ...stage, bulkArmed: !stage.bulkArmed });
      return;
    }

    const resolutions = { ...stage.resolutions };
    if (stage.bulkArmed) {
      resolutions[ALL_KEY] = id;
      runInstall(stage.doc, resolutions);
      return;
    }
    resolutions[row.ref] = id;
    const nextIndex = stage.index + 1;
    if (nextIndex >= stage.queue.length) {
      runInstall(stage.doc, resolutions);
      return;
    }
    setStage({ ...stage, index: nextIndex, resolutions, bulkArmed: false });
  };

  return (
    <Dialog open={open} onClose={closeAndReset} size="md" ariaLabel="install pack" title="install pack">
      <div className="flex flex-col gap-lg">

        <Presence>{(stage.kind === 'pick' || busy) && (
          <div className="flex flex-col gap-md">
            <p className="text-body text-fg-muted">a `.vori.pack` bundle exported from vori — a file, pasted, or a URL to fetch.</p>
            <Segmented options={DOORS} value={door} onChange={(next) => { if (!busy) setDoor(next); }} format={(d) => DOOR_LABEL[d]} />

            {door === 'file' && (
              <input
                type="file" disabled={busy}
                accept=".json,application/json"
                aria-label="choose a pack file"
                onChange={handleFile}
                className="text-body text-fg"
              />
            )}

            <Presence>{door === 'paste' && (
              <div className="flex flex-col gap-sm">
                <TextArea
                  value={pasted} disabled={busy}
                  onChange={(e) => setPasted(e.target.value)}
                  placeholder="paste the bundle's JSON here"
                  aria-label="paste a pack bundle"
                  rows={6}
                  mono
                />
                <div className="flex justify-end">
                  <Button pending={busy} variant="secondary" size="compact" disabled={!pasted.trim()} onClick={handlePaste}>
                    read it
                  </Button>
                </div>
              </div>
            )}</Presence>

            <Presence>{door === 'url' && (
              <div className="flex flex-col gap-sm">
                <TextField
                  type="url"
                  value={url} disabled={busy}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://…/some-pack.vori.pack.json"
                  aria-label="pack URL"
                />
                <div className="flex justify-end">
                  <Button pending={busy} variant="secondary" size="compact" disabled={!url.trim()} onClick={handleUrl}>
                    fetch it
                  </Button>
                </div>
              </div>
            )}</Presence>
          </div>
        )}</Presence>

        <p role="status" className="min-h-6 text-body text-fg-faint">
          {stage.kind === 'planning' ? 'reading the bundle…'
            : stage.kind === 'installing' ? 'installing…' : ''}
        </p>

        {stage.kind === 'review' && (
          <div className="flex flex-col gap-md">
            <p className="text-body text-fg">
              this pack can run commands on your computer. they start switched off; nothing runs until you turn it on.
            </p>
            <ul aria-label="commands in this pack" className="flex flex-col gap-sm">
              {stage.plan.rows.flatMap((row) => (row.runs ?? []).map((cmd, i) => (
                <li key={`${row.ref}:${i}`} className="flex flex-col gap-xs">
                  <span className="text-label text-fg-faint">{row.name} ({row.kind})</span>
                  <code className="whitespace-pre-wrap break-all font-mono text-label text-fg">{cmd}</code>
                </li>
              )))}
            </ul>
            <div className="flex justify-end">
              <Button variant="secondary" size="compact" onClick={() => proceed(stage.doc, stage.plan)}>
                install, switched off
              </Button>
            </div>
          </div>
        )}

        {stage.kind === 'asking' && (() => {
          const row = stage.queue[stage.index];
          const remaining = stage.queue.length - stage.index - 1;
          const options: ChoiceComponent['options'] = row.options.map((o) => ({
            id: o.id, key: o.label, label: o.detail,
          }));
          if (stage.plan.bulk_offer && remaining > 0) {
            options.push({
              id: ALL_KEY,
              key: stage.bulkArmed ? '✓' : '□',
              label: `and do the same for the rest (${remaining} more)`,
            });
          }
          const choiceObj: ChoiceComponent = {
            type: 'choice',
            question: `${row.name} (${row.kind}) already exists — what do you want to do?`,
            options,
          };
          const diffObj: DiffComponent | null = row.diff
            ? { type: 'diff', text: row.diff } : null;
          return (
            <div className="flex flex-col gap-md">
              <span className="font-mono text-label text-fg-faint">
                {stage.index + 1} of {stage.queue.length}
              </span>
              {diffObj && <ComponentRenderer obj={diffObj} />}
              <Choice obj={choiceObj} onSelect={answer} />
            </div>
          );
        })()}

        <Presence>{stage.kind === 'done' && (
          <div className="flex flex-col gap-md">
            <p className="text-body text-fg">{stage.summary}</p>
            <div className="flex justify-end">
              <button
                type="button"
                onClick={closeAndReset}
                className="rounded-sm border border-ok px-md py-xs text-body text-ok"
              >
                done
              </button>
            </div>
          </div>
        )}</Presence>

        <Presence>{stage.kind === 'error' && (
          <div className="flex flex-col gap-md">
            <InlineAlert tone="error" bare>{stage.message}</InlineAlert>
            <div className="flex justify-end gap-sm">
              <button
                type="button"
                onClick={closeAndReset}
                className="rounded-sm border border-line px-md py-xs text-body text-fg-faint"
              >
                close
              </button>
              <button
                type="button"
                onClick={reset}
                className="rounded-sm border border-ok px-md py-xs text-body text-ok"
              >
                try again
              </button>
            </div>
          </div>
        )}</Presence>

        <Presence>{stage.kind !== 'done' && stage.kind !== 'error' && (
          <div className={`flex justify-end pt-md ${ROW_RULE.above}`}>
            <button
              type="button"
              onClick={closeAndReset}
              className="rounded-sm border border-line px-md py-xs text-body text-fg-faint"
            >
              cancel
            </button>
          </div>
        )}</Presence>
      </div>
    </Dialog>
  );
}
