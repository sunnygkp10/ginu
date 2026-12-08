import { pendingAct } from '../../components/pendingAction';
/**
 * Create and edit a trigger (`triggerdoor`) — one modal for both.
 *
 * **Create** is the small real form of workflow redesign plan §4.5 on the
 * medium dialog: a name, a "when", a "do", and "Turn on now". It sends what
 * `createPayload.ts` builds (X4) through `trigger_verb` → `on_ext`, the same
 * call a spoken `ext trigger create` makes, so the server's validator is the
 * authority and its refusals show in the footer in its own words. A trigger
 * made here is created off unless "Turn on now" is ticked.
 *
 * **Edit** still opens the trigger in `ext.raw_edit` (the YAML editor).
 */
import { useEffect, useMemo, useState } from 'react';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Dropdown } from '../../components/Dropdown';
import { TextArea, TextField } from '../../components/Field';
import { Segmented } from '../../components/Segmented';
import { useExtensions, useProjects } from '../../store/slices';
import {
  buildTriggerFields, formProblems, isoWithOffset, localOffsetMinutes,
  type Do, type IntervalUnit, type When,
} from './createPayload';
import { triggerCreate } from './triggerVerb';

const WHEN_LABEL = {
  every: 'Every …', at: 'At a time', task_finished: 'A task finishes',
  file_change: 'A file changes', startup: 'Ginu starts',
} as const;
type WhenKind = keyof typeof WHEN_LABEL;
const WHEN_KINDS = Object.keys(WHEN_LABEL) as WhenKind[];

const DO_LABEL = { workflow: 'Start a workflow', task: 'File a task', attention: 'Ask me' } as const;
type DoKind = keyof typeof DO_LABEL;
const DO_KINDS = Object.keys(DO_LABEL) as DoKind[];

const UNITS: IntervalUnit[] = ['minutes', 'hours', 'days'];
const UNIT_OPTIONS = UNITS.map((u) => ({ value: u, label: u }));

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-xs md:flex-row md:gap-lg">
      <span className="w-16 shrink-0 pt-xs text-label uppercase text-fg-faint">{label}</span>
      <div className="flex min-w-0 flex-1 flex-col gap-sm">{children}</div>
    </div>
  );
}

function Amount({ label, amount, unit, onAmount, onUnit }: {
  label: string; amount: string; unit: IntervalUnit;
  onAmount: (v: string) => void; onUnit: (v: IntervalUnit) => void;
}) {
  return (
    <div className="flex items-center gap-sm">
      <span className="text-body text-fg-muted">{label}</span>
      <TextField
        aria-label={`${label} amount`} inputMode="numeric" className="w-20"
        value={amount} onChange={(e) => onAmount(e.target.value)}
      />
      <Dropdown
        aria-label={`${label} unit`} className="w-32" options={UNIT_OPTIONS}
        value={unit} onChange={(v) => onUnit(v as IntervalUnit)}
      />
    </div>
  );
}

export function TriggerEditModal({ slug, open, onClose, onCreated }: {
  /** null = create */
  slug: string | null;
  open: boolean;
  onClose: () => void;
  onCreated?: (slug: string) => void;
}) {
  const [why, setWhy] = useState('');
  const [creating, setCreating] = useState(false);

  const [name, setName] = useState('');
  const [whenKind, setWhenKind] = useState<WhenKind>('every');
  const [amount, setAmount] = useState('30');
  const [unit, setUnit] = useState<IntervalUnit>('minutes');
  const [atLocal, setAtLocal] = useState('');
  const [target, setTarget] = useState('');
  const [pollAmount, setPollAmount] = useState('5');
  const [pollUnit, setPollUnit] = useState<IntervalUnit>('minutes');
  const [doKind, setDoKind] = useState<DoKind>('workflow');
  const [workflow, setWorkflow] = useState('');
  const [agent, setAgent] = useState('');
  const [brief, setBrief] = useState('');
  const [project, setProject] = useState('');
  const [action, setAction] = useState('');
  const [turnOnNow, setTurnOnNow] = useState(false);

  const workflows = useExtensions((s) => s.data.workflows);
  const agents = useExtensions((s) => s.data.agents);
  const projects = useProjects((s) => s.data.projects);

  useEffect(() => {
    if (open) return;
    setWhy(''); setName(''); setWhenKind('every'); setAmount('30'); setUnit('minutes');
    setAtLocal(''); setTarget(''); setPollAmount('5'); setPollUnit('minutes');
    setDoKind('workflow'); setWorkflow(''); setAgent(''); setBrief(''); setProject('');
    setAction(''); setTurnOnNow(false);
  }, [open]);

  const choices = (rows: { slug: string; name: string }[]) =>
    [{ value: '', label: 'pick one' }, ...rows.map((r) => ({ value: r.slug, label: r.name || r.slug }))];
  const workflowOptions = useMemo(() => choices(workflows ?? []), [workflows]);
  const agentOptions = useMemo(() => choices(agents ?? []), [agents]);
  const projectOptions = useMemo(() => choices(projects ?? []), [projects]);

  const form = useMemo(() => {
    const when: When =
      whenKind === 'every' ? { kind: 'every', amount: Number(amount), unit }
      : whenKind === 'at' ? { kind: 'at', at: isoWithOffset(atLocal, localOffsetMinutes(atLocal ? new Date(atLocal) : new Date())) }
      : whenKind === 'file_change'
        ? { kind: 'file_change', target, ...(pollAmount.trim() ? { pollAmount: Number(pollAmount), pollUnit } : {}) }
      : { kind: whenKind };
    const act: Do =
      doKind === 'workflow' ? { kind: 'workflow', workflow }
      : doKind === 'task' ? { kind: 'task', agent, brief, project }
      : { kind: 'attention', action };
    return { name, when, do: act, turnOnNow };
  }, [name, whenKind, amount, unit, atLocal, target, pollAmount, pollUnit, doKind, workflow, agent, brief, project, action, turnOnNow]);

  const problems = formProblems(form);

  const triggerRawEdit = () => {
    if (!slug) return; return pendingAct('trigger_raw_edit', { slug }, (ok, r) => {
      if (!ok) { setWhy(r); return; }
      onClose();
    });
  };

  const create = async () => {
    if (problems.length) { setWhy(problems[0]); return; }
    setCreating(true);
    setWhy('');
    const r = await triggerCreate({ ...buildTriggerFields(form) });
    setCreating(false);
    if (!r.ok) { setWhy(r.message); return; }
    const made = typeof r.item?.slug === 'string' ? r.item.slug : '';
    onClose();
    if (!slug && made && onCreated) onCreated(made);
  };

  const refusal = why ? (
    <span role="alert" className="mr-auto min-w-0 text-body" style={{ color: 'var(--error)' }}>{why}</span>
  ) : <span className="mr-auto" />;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="md"
      ariaLabel={slug ? `edit ${slug}` : 'new trigger'}
      title={slug ? 'Edit trigger' : 'New trigger'}
      footer={slug ? (
        <>
          <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
          <Button size="compact" onClick={triggerRawEdit}>edit in YAML</Button>
        </>
      ) : (
        <>
          {refusal}
          <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
          <Button variant="primary" size="compact" disabled={creating} onClick={create}>
            {creating ? 'Creating…' : 'Create'}
          </Button>
        </>
      )}
    >
      {slug ? (
        <p className="text-body text-fg-faint">
          Edit the definition in the YAML editor — "edit in YAML" opens it on the review panel.
        </p>
      ) : (
        <>
          <Row label="Name">
            <TextField
              aria-label="Name" placeholder="Morning digest"
              value={name} onChange={(e) => setName(e.target.value)}
            />
          </Row>

          <Row label="When">
            <div className="hidden md:flex">
              <Segmented options={WHEN_KINDS} value={whenKind} onChange={setWhenKind}
                         format={(k) => WHEN_LABEL[k]} />
            </div>
            <Dropdown
              aria-label="When kind" className="md:hidden"
              options={WHEN_KINDS.map((k) => ({ value: k, label: WHEN_LABEL[k] }))}
              value={whenKind} onChange={(v) => setWhenKind(v as typeof whenKind)}
            />
            {whenKind === 'every' && (
              <Amount label="Every" amount={amount} unit={unit} onAmount={setAmount} onUnit={setUnit} />
            )}
            {whenKind === 'at' && (
              <TextField aria-label="Date and time" type="datetime-local" value={atLocal}
                         onChange={(e) => setAtLocal(e.target.value)} />
            )}
            {whenKind === 'file_change' && (
              <>
                <TextField aria-label="Path or glob" mono placeholder="docs/**/*.md"
                           value={target} onChange={(e) => setTarget(e.target.value)} />
                <Amount label="Look every" amount={pollAmount} unit={pollUnit}
                        onAmount={setPollAmount} onUnit={setPollUnit} />
              </>
            )}
          </Row>

          <Row label="Do">
            <div className="hidden md:flex">
              <Segmented options={DO_KINDS} value={doKind} onChange={setDoKind}
                         format={(k) => DO_LABEL[k]} />
            </div>
            <Dropdown
              aria-label="Do kind" className="md:hidden"
              options={DO_KINDS.map((k) => ({ value: k, label: DO_LABEL[k] }))}
              value={doKind} onChange={(v) => setDoKind(v as typeof doKind)}
            />
            {doKind === 'workflow' && (
              <Dropdown label="Workflow" options={workflowOptions} value={workflow} onChange={setWorkflow} />
            )}
            {doKind === 'task' && (
              <>
                <Dropdown label="Agent" options={agentOptions} value={agent} onChange={setAgent} />
                <TextArea label="Brief" rows={3} value={brief} onChange={(e) => setBrief(e.target.value)} />
                <Dropdown label="Project" options={projectOptions} value={project} onChange={setProject} />
              </>
            )}
            {doKind === 'attention' && (
              <TextField label="Action" placeholder="Review the nightly report"
                         value={action} onChange={(e) => setAction(e.target.value)} />
            )}
          </Row>

          <Row label="">
            <label className="flex items-center gap-sm">
              <input type="checkbox" checked={turnOnNow}
                     onChange={(e) => setTurnOnNow(e.target.checked)} className="shrink-0" />
              <span className="text-body text-fg">Turn on now</span>
            </label>
          </Row>
        </>
      )}
    </Dialog>
  );
}
