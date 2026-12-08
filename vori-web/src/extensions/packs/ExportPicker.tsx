import { TextField } from '../../components/Field';
import { Button } from '../../components/Button';
/**
 * The export picker (packsui, task 32) — the overview's "export pack"
 * button, wired to `ext.pack_export_picker`/`ext.pack_export`. Per-kind
 * headers tick and untick the whole group; the footer counts what is
 * actually selected and how many bytes it is; a secret-lint hit (the same
 * lint `export_plan()` itself runs — never a second detector) is shown
 * struck through with its reason and can never be ticked, matching what
 * `export()` would silently do with it anyway.
 *
 * Reuses task 7's shared kit (`ExtensionList`/`ExtensionRow`) for the
 * item listing rather than drawing its own rows.
 */
import { useEffect, useRef, useState } from 'react';
import { connection } from '../../connection/connection';
import { useServerQuery } from '../../connection/query';
import { useLive } from '../../store/live';
import { Dialog } from '../../components/Dialog';
import { ExtensionList } from '../shared/ExtensionList';
import { ExtensionRow } from '../shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import type { ExportPickerGroup } from './types';

function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  return `${(n / 1024).toFixed(1)} KB`;
}

function kindLabel(kind: string): string {
  return kind.length ? kind[0].toUpperCase() + kind.slice(1) : kind;
}

function GroupHeaderCheckbox({ state, onToggle }: {
  state: 'all' | 'none' | 'some';
  onToggle: () => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = state === 'some';
  }, [state]);
  return (
    <input
      ref={ref}
      type="checkbox"
      aria-label="select all in this group"
      checked={state === 'all'}
      onChange={onToggle}
      className="vori-tap-min h-3.5 w-3.5 shrink-0 accent-ok"
    />
  );
}

export function ExportPicker({ open, onClose }: { open: boolean; onClose: () => void }) {
  const query = useServerQuery<{ groups: ExportPickerGroup[] }>(
    'ext.pack_export_picker', {}, { enabled: open },
  );
  const groups = query.data?.groups ?? [];

  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [exporting, setExporting] = useState(false);

  // Seed selection from the server's tick-all-by-default default the
  // moment the picker actually has data to seed from — struck (secret-lint
  // hit) rows never start checked, whatever the server says, so a stale
  // response can never tick one.
  useEffect(() => {
    if (!open || !query.data) return;
    const init: Record<string, boolean> = {};
    for (const g of query.data.groups) {
      for (const item of g.items) {
        init[`${item.kind}:${item.slug}`] = item.checked && !item.secret_reason;
      }
    }
    setChecked(init);
  }, [open, query.data]);


  const ref = (kind: string, slug: string) => `${kind}:${slug}`;

  const groupState = (g: ExportPickerGroup): 'all' | 'none' | 'some' => {
    const selectable = g.items.filter((i) => !i.secret_reason);
    if (selectable.length === 0) return 'none';
    const n = selectable.filter((i) => checked[ref(i.kind, i.slug)]).length;
    if (n === 0) return 'none';
    if (n === selectable.length) return 'all';
    return 'some';
  };

  const toggleGroup = (g: ExportPickerGroup) => {
    const next = groupState(g) !== 'all';
    setChecked((prev) => {
      const out = { ...prev };
      for (const item of g.items) {
        if (item.secret_reason) continue;
        out[ref(item.kind, item.slug)] = next;
      }
      return out;
    });
  };

  const selected = groups.flatMap((g) => g.items)
    .filter((i) => !i.secret_reason && checked[ref(i.kind, i.slug)]);
  const totalBytes = selected.reduce((sum, i) => sum + i.bytes, 0);

  const handleExport = () => {
    if (!name.trim() || selected.length === 0 || exporting) return;
    setExporting(true);
    connection.command('ext.pack_export', {
      selection: selected.map((i) => [i.kind, i.slug]),
      name: name.trim(),
      description: description.trim(),
    }, (ok, why, data) => {
      setExporting(false);
      if (!ok) {
        useLive.getState().toast(`✕ export failed${why ? ` — ${why}` : ''}`, true);
        return;
      }
      const result = data as { doc: Record<string, unknown>; struck: Array<{ name: string; reason: string }> };
      const blob = new Blob([JSON.stringify(result.doc, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${String(result.doc.slug ?? 'export')}.vori.pack.json`;
      a.click();
      URL.revokeObjectURL(url);
      const struckNote = result.struck.length
        ? ` (${result.struck.length} item(s) left out — see the picker)` : '';
      useLive.getState().toast(`exported ${selected.length} item(s)${struckNote}`);
      onClose();
    });
  };

  return (
    <Dialog open={open} onClose={onClose} size="md" ariaLabel="export pack" title="export pack"
            footer={<>
              <span className="mr-auto font-mono text-label text-fg-faint">
                {selected.length} item(s) · {fmtBytes(totalBytes)}
              </span>
              <Button type="button" variant="ghost" size="compact" onClick={onClose}>cancel</Button>
              <Button type="button" variant="primary" size="compact" pending={exporting}
                      disabled={!name.trim() || selected.length === 0 || exporting} onClick={handleExport}>
                {exporting ? 'exporting…' : 'export'}
              </Button>
            </>}>
      <div className="flex flex-col gap-lg">

        <div className="flex flex-col gap-sm">
          <TextField
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="pack name"
            aria-label="pack name"
          />
          <TextField
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="description (optional)"
            aria-label="pack description"
          />
        </div>

        <div className="flex max-h-96 flex-col gap-lg overflow-y-auto">
          {groups.length === 0 ? (
            <EmptyState icon={<span />} message="nothing installed yet" sayItHint="install something first" />
          ) : (
            groups.map((g) => (
              <ExtensionList
                key={g.kind}
                title={`${kindLabel(g.kind)} (${g.items.length})`}
                isEmpty={false}
                emptyState={null}
                actions={<GroupHeaderCheckbox state={groupState(g)} onToggle={() => toggleGroup(g)} />}
              >
                {g.items.map((item) => {
                  const struck = !!item.secret_reason;
                  return (
                    <label
                      key={item.slug}
                      className={`flex items-start gap-md ${struck ? 'cursor-not-allowed opacity-50' : 'cursor-pointer'}`}
                    >
                      <input
                        type="checkbox"
                        checked={!struck && !!checked[ref(item.kind, item.slug)]}
                        disabled={struck}
                        onChange={() => setChecked((prev) => ({
                          ...prev, [ref(item.kind, item.slug)]: !prev[ref(item.kind, item.slug)],
                        }))}
                        className="vori-tap-min mt-md h-3.5 w-3.5 shrink-0 accent-ok"
                      />
                      <div className={`min-w-0 flex-1 ${struck ? 'line-through' : ''}`}>
                        <ExtensionRow
                          name={item.name}
                          useWhen={struck ? `left out — ${item.secret_reason}` : fmtBytes(item.bytes)}
                        />
                      </div>
                    </label>
                  );
                })}
              </ExtensionList>
            ))
          )}
        </div>
      </div>
    </Dialog>
  );
}
