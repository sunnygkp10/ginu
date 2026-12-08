import { Page } from '../../components/Page';
import { InlineAlert } from '../../components/InlineAlert';
import { TextField } from '../../components/Field';
import { PageHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
/**
 * Import — wiring the real acts (onboarding design §9.1–§9.6, §12.1 item 4,
 * task 3.11). *Scan* calls `onboarding_scan`; the item list renders
 * whatever `session.onboarding.scan` last published — live groups, not
 * local state, so a re-scan or an import's own rescan (§9.4 step 5) show
 * up here without this screen doing anything else. *Import selected* /
 * *Import nothing* both call `onboarding_import`, and
 * `session.onboarding.import` carries progress and errors while it runs.
 *
 * No props: Settings › Data's "Import context…" (task 3.10) reuses this
 * component as-is, because the pre-fill it needs — the last folders this
 * machine scanned — already rides `session.onboarding.scan.roots`, the
 * same field a fresh first run leaves at `[]`.
 *
 * *Import selected* and *Import nothing* are this step's whole advance
 * control, not just its import trigger: each also answers `onboarding_step`
 * for `import` (done / skipped) — but only while this screen is actually
 * the live onboarding step. Settings reuses this same component after
 * onboarding is long over, where `onboarding.step` is never `'import'`, so
 * the settings reuse never touches the first-run record.
 */

import { FolderPlus, RefreshCw, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { SessionSlice } from 'vori-types';
import { Button } from '../../components/Button';
import { NotWiredButton } from '../../components/NotWired';
import { connection } from '../../connection/connection';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useSession } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'
import { Card } from '../../components/Card';

type Onboarding = NonNullable<SessionSlice['onboarding']>;
type ScanState = Onboarding['scan'];
type ScanItem = ScanState['groups'][number]['items'][number];
type ImportState = Onboarding['import'];

const EMPTY_SCAN: ScanState = { state: 'idle', groups: [], roots: [] };
const EMPTY_IMPORT: ImportState = { state: 'idle', done: 0, total: 0, errors: [] };

//: an item's default selection on a fresh scan (§9.2): already-imported
//: stays unchecked, a changed source is checked because import supersedes
//: it, and so is a brand-new item — the common case a first scan exists
//: for. Blocked items can never be selected, checked or not.
const CHECKED_BY_DEFAULT = new Set(['new', 'changed']);

function statusNote(item: ScanItem): string {
  if (item.status === 'blocked') return item.blocked_reason || 'blocked';
  if (item.status === 'imported') return 'already imported';
  if (item.status === 'changed') return 'changed since last import';
  return '';
}

export function Import() {
  const onboarding = useSession((s) => s.data.onboarding);
  const scanWired = useWired({ acts: ['onboarding_scan'] });
  const importWired = useWired({ acts: ['onboarding_import'] });
  const stepWired = useWired({ acts: ['onboarding_step'] });
  const [continueError, setContinueError] = useState('');

  const isOnboardingStep = onboarding?.step === 'import';
  const scan = onboarding?.scan ?? EMPTY_SCAN;
  const imp = onboarding?.import ?? EMPTY_IMPORT;

  const [roots, setRoots] = useState<string[]>([]);
  const [rootInput, setRootInput] = useState('');
  const [selected, setSelected] = useState<Set<string>>(new Set());

  // §9.6 / task 3.10: wherever this screen is opened from, it starts from
  // whatever folders the last scan on this machine used — set once, so
  // typing here afterwards is never overwritten by a later publish.
  const seeded = useRef(false);
  useEffect(() => {
    if (seeded.current || scan.roots.length === 0) return;
    seeded.current = true;
    setRoots(scan.roots);
  }, [scan.roots]);

  const items = useMemo(() => scan.groups.flatMap((g) => g.items), [scan.groups]);
  const scanKey = items.map((i) => i.id).join(',');

  // A fresh scan result picks its own defaults every time the set of items
  // actually changes — including after an import's own rescan, which is
  // how a just-imported item shows up unchecked without this screen
  // tracking "did an import just happen" itself.
  useEffect(() => {
    setSelected(new Set(items.filter((i) => CHECKED_BY_DEFAULT.has(i.status)).map((i) => i.id)));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on scanKey
  }, [scanKey]);

  const importing = imp.state === 'running';
  const scanning = scan.state === 'running';

  const addRoot = () => {
    const path = rootInput.trim();
    if (!path || roots.includes(path)) return;
    setRoots((prev) => [...prev, path]);
    setRootInput('');
  };

  const removeRoot = (path: string) => setRoots((prev) => prev.filter((p) => p !== path));

  const toggle = (item: ScanItem) => {
    if (item.status === 'blocked') return;
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(item.id)) next.delete(item.id); else next.add(item.id);
      return next;
    });
  };

  const scanNow = () => connection.act('onboarding_scan', { roots });

  const advanceStep = (state: 'done' | 'skipped') => {
    if (!isOnboardingStep || !stepWired.wired) return;
    setContinueError('');
    connection.act('onboarding_step', { step: 'import', state }, (ok, why) => {
      if (!ok) setContinueError(why || 'could not continue');
    });
  };

  const importSelected = () => connection.act('onboarding_import', { items: [...selected] }, (ok) => {
    if (ok) advanceStep('done');
  });
  const importNothing = () => connection.act('onboarding_import', { items: [] }, (ok) => {
    if (ok) advanceStep('skipped');
  });

  return (
    <Page gap="loose" natural>
      <PageHeader
        info={<InfoIcon surface="onboarding-import" />}
        description="Bring in instructions and memory another CLI already holds — user-level, plus any project folder you name below."
      >
        Import
      </PageHeader>

      <section className="flex flex-col gap-sm">
        <h2 className="text-subhead font-medium text-fg">Project folders</h2>
        {roots.length > 0 && (
          <ul className="flex flex-col gap-2xs">
            {roots.map((root) => (
              <li key={root} className="flex items-center gap-sm font-mono text-body text-fg-muted">
                {root}
                <button
                  onClick={() => removeRoot(root)}
                  aria-label={`remove ${root}`}
                  className="text-fg-faint transition hover:text-fg"
                >
                  <X size={ICON.micro} aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex items-center gap-sm">
          <TextField
            value={rootInput}
            onChange={(e) => setRootInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && addRoot()}
            placeholder="/path/to/a/project"
            className="w-full max-w-sm"
          />
          <Button variant="secondary" onClick={addRoot} disabled={!rootInput.trim()}>
            <FolderPlus size={ICON.inline} aria-hidden="true" /> Add a project folder
          </Button>
        </div>
        <Presence>{(scan.missing?.length ?? 0) > 0 && (
          <InlineAlert tone="error" bare>
            not a folder: {scan.missing!.join(', ')}
          </InlineAlert>
        )}</Presence>
      </section>

      {scanWired.wired ? (
        <Button pending={scanning} variant="secondary" className="self-start" disabled={scanning} onClick={scanNow}>
          <RefreshCw size={ICON.inline} aria-hidden="true" className={scanning ? 'animate-spin' : ''} />
          {scanning ? 'scanning…' : 'Scan'}
        </Button>
      ) : <NotWiredButton label="Scan" />}

      <Presence>{scan.state === 'error' && scan.error && (
        <InlineAlert tone="error" bare>{scan.error}</InlineAlert>
      )}</Presence>

      <Presence>{items.length === 0 && (
        <p className="text-body text-fg-faint">
          {scanning ? 'Scanning…'
            : scan.state === 'done' ? 'Nothing found in the folders scanned.'
            : 'Nothing scanned yet.'}
        </p>
      )}</Presence>

      <div className="flex flex-col gap-lg">
        {scan.groups.map((group) => (
          <Card key={group.key} className="flex flex-col gap-sm">
            <h3 className="text-body font-medium text-fg">
              {group.label} <span className="font-mono text-fg-faint">({group.count})</span>
            </h3>
            <div className="flex flex-col gap-sm">
              {group.items.map((item) => {
                const note = statusNote(item);
                return (
                  <label key={item.id} className={`flex items-start gap-md ${item.status === 'blocked' ? 'opacity-50' : ''}`}>
                    <input
                      type="checkbox"
                      checked={selected.has(item.id)}
                      disabled={item.status === 'blocked'}
                      onChange={() => toggle(item)}
                      className="mt-3xs h-4 w-4 shrink-0" style={{ accentColor: 'var(--listening)' }}
                    />
                    <span className="flex min-w-0 flex-1 flex-col">
                      <span className="text-body text-fg">{item.title}</span>
                      <span className="font-mono text-body text-fg-faint">{item.path} → {item.destination}</span>
                      {note && (
                        <span className={`text-body ${item.status === 'blocked' ? 'text-error' : 'text-fg-faint'}`}>{note}</span>
                      )}
                    </span>
                  </label>
                );
              })}
            </div>
          </Card>
        ))}
      </div>

      <Presence>{imp.state !== 'idle' && (
        <Card className="flex flex-col gap-2xs">
          <Presence>{imp.state === 'running' && (
            <p className="font-mono text-body text-fg-muted">importing {imp.done} of {imp.total}…</p>
          )}</Presence>
          <Presence>{imp.state === 'done' && (
            <p className="font-mono text-body text-fg-muted">
              {imp.written ? `imported ${imp.written} of ${imp.total}` : 'nothing imported'}
            </p>
          )}</Presence>
          {imp.errors.length > 0 && (
            <ul className="flex flex-col gap-3xs">
              {imp.errors.map((e, i) => (
                <li key={`${e.id}-${i}`} className="text-body text-error">{e.id ? `${e.id}: ` : ''}{e.why}</li>
              ))}
            </ul>
          )}
        </Card>
      )}</Presence>

      <div className="flex flex-wrap gap-md">
        {importWired.wired ? (
          <>
            <Button pending={importing} variant="secondary" disabled={importing} onClick={importNothing}>
              {importing ? 'importing…' : 'Import nothing'}
            </Button>
            <Button pending={importing} variant="primary" disabled={importing || selected.size === 0} onClick={importSelected}>
              Import selected ({selected.size})
            </Button>
          </>
        ) : (
          <>
            <NotWiredButton label="Import nothing" />
            <NotWiredButton label={`Import selected (${selected.size})`} />
          </>
        )}
      </div>

      <Presence>{continueError && <InlineAlert tone="error" bare>{continueError}</InlineAlert>}</Presence>
    </Page>
  );
}
