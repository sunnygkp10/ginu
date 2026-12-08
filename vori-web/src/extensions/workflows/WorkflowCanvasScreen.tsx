/**
 * `/extensions/workflows/:slug` — the workflow page (`workflowcanvas` task
 * 69, made editable by `workflowedit` task 70): the graph on the left, the
 * step inspector on the right. A click still just selects a step; every
 * actual write goes through the inspector's own fields, on blur, or
 * through this header's name/use-when/pause controls — all the same
 * `workflow_verb` act, the identical door a spoken `ext workflow …` call
 * uses.
 *
 * The definition comes from `ext.read`, not from the `extensions` slice.
 * The slice's row is `workflows._facade_row` — twelve keys plus
 * `description`, `trigger` and a `step_count` — deliberately without the
 * steps themselves, since a list screen has no use for them and every
 * open workflow would otherwise ride on every state push. The list row is
 * still what names the workflow and says whether it is on; the two are
 * joined here, the same split `SurfaceDetailScreen` draws between its row
 * and its `ext.read` body. A step-level write lands as a vault commit,
 * which republishes `extensions` and invalidates every `ext.*` query
 * (`connection/query.ts`'s `PATCH_INVALIDATES`) — so `ext.read` and
 * `ext.workflow_report` both refetch on their own; nothing here manually
 * refetches after a successful edit.
 *
 * Positions are computed by `layoutWorkflow` on every render and never
 * stored. A voice-built graph arrives with no coordinates in it, and
 * nothing on this page can create any — an edit reshapes the graph, the
 * canvas just re-lays it out and eases into the new positions
 * (`WorkflowCanvas`'s own `--dur-swap` transition).
 */
import { Page } from '../../components/Page';
import { Sheet } from '../../components/Sheet';
import { History, Workflow as WorkflowIcon } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import type { WorkflowRunDetail } from 'vori-types';
import { useNavigate, useParams } from 'react-router-dom';
import { Breadcrumb } from '../../app/crumbs';
import { Button } from '../../components/Button';
import { NotWired } from '../../components/NotWired';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useServerQuery } from '../../connection/query';
import { useExtActivity, useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { EmptyState } from '../../components/EmptyState';
import { EnableToggle } from '../shared/EnableToggle';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import { INTENT } from '../../screens/extensions/intent';
import { EditableText } from './fields';
import { PauseMenu } from './PauseMenu';
import { RunButton } from './RunButton';
import { StatusStrip } from './StatusStrip';
import { stripModel } from './stripModel';
import { StepInspector } from './StepInspector';
import { WorkflowCanvas } from './WorkflowCanvas';
import { layoutWorkflow } from './layout';
import { OrientationControl } from './OrientationControl';
import { useOrientation } from './orientation';
import { primaryActivity, runBlockReason, stepRunStates, triggerSummary } from './format';
import { groupProblems, type WorkflowReport } from './validation';
import { workflowEdit, workflowEnable } from './workflowVerb';
import { stepLabel, type WorkflowDefinition } from './graph';
import type { WorkflowAreaRows, WorkflowExtensionRow, WorkflowRunActivity } from './types';
import { ICON } from '../../components/icons'

export function WorkflowCanvasScreen() {
  const { slug = '' } = useParams();
  const navigate = useNavigate();
  const wired = useWired({ slices: ['extensions', 'ext_activity'], queries: ['ext.read', 'ext.workflow_report'] });
  const extensions = useExtensions((s) => s.data);
  const row = extensions.workflows?.find((r) => r.slug === slug) as WorkflowExtensionRow | undefined;
  const activity = useExtActivity((s) => s.data.runs) as unknown as WorkflowRunActivity[];
  const liveRun = useMemo(
    () => primaryActivity((activity ?? []).filter((r) => r.workflow === slug)), [activity, slug]);
  const runStates = useMemo(() => stepRunStates(liveRun), [liveRun]);
  const [selected, setSelected] = useState<string | null>(null);
  const [why, setWhy] = useState('');
  // The run the strip reports on: the live one, else the last one this page
  // saw live — kept after it ends, until the page is left.
  const [seenRun, setSeenRun] = useState('');
  useEffect(() => { if (liveRun?.run_id) setSeenRun(liveRun.run_id); }, [liveRun?.run_id]);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!liveRun) return undefined;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [Boolean(liveRun)]);

  const read = useServerQuery<{ envelope: WorkflowDefinition }>(
    'ext.read', { kind: 'workflow', slug }, { enabled: wired.wired && Boolean(slug) });
  const reportQuery = useServerQuery<WorkflowReport>(
    'ext.workflow_report', { slug }, { enabled: wired.wired && Boolean(slug) });

  const stripRunId = liveRun?.run_id || seenRun;
  // With no run live or seen, the side panel's "Last run" still wants the
  // latest one on record.
  const latest = useServerQuery<{ runs: { run_id: string }[] }>(
    'ext.workflow_runs', { slug, limit: 1 },
    { enabled: wired.wired && Boolean(slug) && !stripRunId });
  const panelRunId = stripRunId || latest.data?.runs?.[0]?.run_id || '';
  const runDetail = useServerQuery<WorkflowRunDetail>(
    'ext.workflow_run', { slug, run_id: panelRunId },
    { enabled: wired.wired && Boolean(slug) && Boolean(panelRunId) });

  const def = read.data?.envelope;
  const orientation = useOrientation();
  const layout = useMemo(() => layoutWorkflow(def, { direction: orientation.direction }), [def, orientation.direction]);
  const selectedStep = layout.nodes.find((n) => n.id === selected)?.step ?? null;

  const knownIds = useMemo(() => new Set(layout.nodes.map((n) => n.id)), [layout]);
  const grouped = useMemo(() => groupProblems(reportQuery.data, knownIds), [reportQuery.data, knownIds]);
  const concurrency = (def?.settings as { concurrency?: { on_busy?: string } } | undefined)?.concurrency;
  const titleOf = (id: string) => {
    const st = layout.nodes.find((n) => n.id === id)?.step;
    return st ? stepLabel(st) : id;
  };
  const strip = stripModel({ live: liveRun, detail: stripRunId ? runDetail.data : undefined, titleOf, now });
  const blockedReason = runBlockReason({
    enabled: Boolean(row?.enabled), problemSteps: grouped.byStep.size,
    live: Boolean(liveRun), onBusy: concurrency?.on_busy,
  });

  const rows: WorkflowAreaRows = {
    agents: extensions.agents, skills: extensions.skills, integrations: extensions.integrations,
    surfaces: extensions.surfaces, workflows: extensions.workflows, triggers: extensions.triggers,
  };

  if (!wired.wired) return <NotWired what="extensions · workflows · the canvas" />;
  if (!row) {
    return (
      <Page natural>
        <Breadcrumb />
        <NotWired what={`extensions · workflows · ${slug || 'unknown'} (no such workflow)`} />
      </Page>
    );
  }

  const editField = (patch: Record<string, unknown>) => {
    setWhy('');
    workflowEdit(slug, patch).then((r) => { if (!r.ok) setWhy(r.message); });
  };

  return (
    <Page>
      <div className="flex items-center gap-md">
        <Breadcrumb />
        <InfoIcon surface="extensions-workflows" />
        <span className="flex-1" />
        <Button variant="ghost" size="compact" onClick={() => navigate(`/extensions/workflows/${slug}/runs`)}>
          <span className="flex items-center gap-xs whitespace-nowrap"><History size={ICON.inline} strokeWidth={1.5} /> run history</span>
        </Button>
      </div>

      <header className="flex flex-col gap-sm">
        <div className="flex flex-wrap items-center gap-x-md gap-y-sm">
          <EnableToggle
            enabled={row.enabled} label={row.name}
            onToggle={(next) => { setWhy(''); workflowEnable(slug, next).then((r) => { if (!r.ok) setWhy(r.message); }); }}
          />
          <div className="min-w-40 max-w-sm flex-1">
            <EditableText label="name" textClass="text-subhead font-semibold" value={row.name} onCommit={(v) => editField({ name: v })} placeholder="name" />
          </div>
          <span className="flex flex-wrap items-center justify-end gap-sm max-md:w-full md:ml-auto">
            {strip?.live && <PauseMenu runId={strip.runId} state={strip.state} />}
            <RunButton
              slug={slug} name={row.name} inputs={def?.inputs} blockedReason={blockedReason}
            />
          </span>
        </div>
        <EditableText label="description" value={row.use_when} placeholder="use-when — one line" onCommit={(v) => editField({ use_when: v })} />
        {why && <ValidationRefusal message={why} />}
        <span className="flex flex-wrap items-center gap-xs font-mono text-label text-fg-faint">
          {triggerSummary(row.trigger)}
          <span aria-hidden>·</span>
          {row.step_count} step{row.step_count === 1 ? '' : 's'}
          <span aria-hidden>·</span>
          {row.enabled ? 'on' : 'paused'}
        </span>
      </header>

      {strip && <StatusStrip model={strip} slug={slug} />}

      <div className="flex min-h-0 flex-1 flex-col gap-lg lg:flex-row">
        <Sheet level="well" className="flex min-h-96 min-w-0 flex-1 flex-col lg:min-h-64">
         {orientation.adjustable && layout.nodes.length > 0 && (
           <div className="flex shrink-0 justify-end p-xs">
             <OrientationControl value={orientation.choice} onChange={orientation.set} />
           </div>
         )}
         <div className="min-h-0 flex-1 overflow-auto vori-canvas-dots">
          {read.isPending ? (
            <div className="p-lg font-mono text-body text-fg-faint">reading the definition…</div>
          ) : layout.nodes.length === 0 ? (
            <EmptyState
              icon={<WorkflowIcon size={ICON.nav} strokeWidth={1.5} />}
              message="no steps yet — this workflow is a name and a use-when so far"
              sayItHint={INTENT.workflows.say}
            />
          ) : (
            <div className="flex min-h-full min-w-full">
            <WorkflowCanvas
              direction={orientation.direction}
              layout={layout}
              selected={selected}
              problemStepIds={new Set(grouped.byStep.keys())}
              runStates={runStates}
              onSelect={(id) => setSelected((was) => (was === id ? null : id))}
            />
            </div>
          )}
         </div>
        </Sheet>

        <StepInspector
          def={def ?? {}} slug={slug} step={selectedStep} selected={selected}
          problems={selectedStep ? (grouped.byStep.get(selectedStep.id) ?? []) : []}
          generalProblems={grouped.general}
          rows={rows} lastRunDetail={runDetail.data}
          onStepAdded={(id) => setSelected(id)}
          onStepDeleted={() => setSelected(null)}
          onSelect={setSelected}
          onBack={() => setSelected(null)}
        />
      </div>
    </Page>
  );
}
