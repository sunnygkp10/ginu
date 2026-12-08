/**
 * `/extensions/agents/new` (agentswrite, task 14) — the Agents builder.
 * One column: name; use-when with a `propose` button calling task 12's
 * draft-and-show flow (`agent_propose`) — nothing here is a use-when
 * until it's explicitly accepted, and `create` stays disabled until it
 * is; tier and mandate as two independent radio groups (decision 7: all
 * nine pairs are legal, three deliberately show a dash slot rather than
 * being an error); products/tools/integrations/skills as chip fields;
 * body in Monaco. Nothing is written until `create` is pressed
 * (`agent_create`, which always accepts — the gate above is what makes
 * that safe).
 */
import { Page } from '../../components/Page';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Breadcrumb } from '../../app/crumbs';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { Button } from '../../components/Button';
import { TextField } from '../../components/Field';
import { NotWired } from '../../components/NotWired';
import { connection } from '../../connection/connection';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { RadioGroup, type RadioOption } from '../../extensions/shared/RadioGroup';
import { ChipField } from '../../extensions/shared/ChipField';
import { ValidationRefusal } from '../../extensions/shared/ValidationRefusal';
import MonacoEditField from '../../editor/MonacoEditField';
import { slotLabel, type AgentExtensionRow } from './AgentsListScreen';
import { canCreateAgent } from './agentCreateGate';
import { ceilingOptions, defaultCeiling } from './AgentCeiling';
import { Tag } from '../../components/Tag';

type Tier = 'light' | 'standard' | 'deep';
type Mandate = 'code' | 'tests' | 'read_only';

const TIER_OPTIONS: readonly RadioOption<Tier>[] = [
  { value: 'light', label: 'light', note: 'the cheap, fast engine — a known change or a known routine, no judgement calls' },
  { value: 'standard', label: 'standard', note: 'the ordinary engine — building or writing the thing, solving the immediate problem' },
  { value: 'deep', label: 'deep', note: 'the expensive, capable engine — subtle problems, real design or creative decisions' },
];

const MANDATE_OPTIONS: readonly RadioOption<Mandate>[] = [
  { value: 'code', label: 'code', note: 'touches the deliverable — no restriction beyond its own tools list' },
  { value: 'tests', label: 'tests', note: 'prompt text only — the harness does not check it, the agent is simply asked not to change what it verifies' },
  { value: 'read_only', label: 'read-only', note: 'the harness refuses its edits, not just the prompt — enforced by the permission gate before a tool runs' },
];

export function AgentNewScreen() {
  const navigate = useNavigate();
  const rows = useExtensions((s) => s.data.agents) as AgentExtensionRow[];
  const wired = useWired({ acts: ['agent_propose', 'agent_create'] });

  const [name, setName] = useState('');
  const [useWhen, setUseWhen] = useState('');
  const [useWhenAccepted, setUseWhenAccepted] = useState(false);
  const [proposing, setProposing] = useState(false);
  const [tier, setTier] = useState<Tier>('standard');
  const [mandate, setMandate] = useState<Mandate>('code');
  // "" = the mandate's default, so it follows a later mandate change
  const [ceiling, setCeiling] = useState('');
  const [products, setProducts] = useState<string[]>([]);
  const [tools, setTools] = useState<string[]>([]);
  const [integrations, setIntegrations] = useState<string[]>([]);
  const [skills, setSkills] = useState<string[]>([]);
  const [body, setBody] = useState('');
  const [why, setWhy] = useState('');
  const [creating, setCreating] = useState(false);

  if (!wired.wired) return <NotWired what="extensions · agents · new" />;

  const slot = slotLabel(rows, tier, mandate);
  const canCreate = canCreateAgent(name, useWhen, useWhenAccepted, creating);

  const editUseWhen = (v: string) => {
    setUseWhen(v);
    setUseWhenAccepted(false);
  };

  const propose = () => {
    if (!name.trim()) return;
    setProposing(true);
    setWhy('');
    connection.act('agent_propose', { name: name.trim(), description: body },
      (ok, r, data) => {
        setProposing(false);
        if (!ok) { setWhy(r); return; }
        const proposed = (data as { use_when?: string } | undefined)?.use_when ?? '';
        setUseWhen(proposed);
        setUseWhenAccepted(false);
      });
  };

  const create = () => {
    if (!canCreate) return;
    setCreating(true);
    setWhy('');
    connection.act('agent_create', {
      name: name.trim(), use_when: useWhen.trim(), tier, mandate, ceiling,
      products, tools, integrations, skills, body,
    }, (ok, r, data) => {
      setCreating(false);
      if (!ok) { setWhy(r); return; }
      const slug = (data as { slug?: string } | undefined)?.slug;
      navigate(slug ? `/extensions/agents/${slug}` : '/extensions/agents');
    });
  };

  return (
    <Page scroll>
      <div className="flex items-center gap-md empty:hidden">
        <Breadcrumb />
        <InfoIcon surface="extensions-agents" />
      </div>

      <div className="flex max-w-2xl flex-col gap-xl pb-3xl">
        <div className="flex flex-col gap-xs">
          <span className="font-mono text-label uppercase text-fg-faint">name</span>
          <TextField
            autoFocus value={name} onChange={(e) => setName(e.target.value)}
            placeholder="what Ginu will call it"
          />
        </div>

        <div className="flex flex-col gap-xs">
          <span className="font-mono text-label uppercase text-fg-faint">use-when</span>
          <div className="flex items-center gap-sm">
            <TextField
              value={useWhen} onChange={(e) => editUseWhen(e.target.value)}
              placeholder="one line — when should this agent be picked?" className="flex-1"
            />
            <Button pending={proposing} variant="secondary" size="compact" disabled={!name.trim() || proposing} onClick={propose}>
              {proposing ? 'proposing…' : 'propose'}
            </Button>
          </div>
          {useWhen.trim() && (
            useWhenAccepted ? (
              <span className="font-mono text-label" style={{ color: 'var(--ok)' }}>✓ accepted</span>
            ) : (
              <div className="flex items-center gap-sm">
                <span className="font-mono text-label text-fg-faint">not yet accepted — nothing saves until this line is</span>
                <Button variant="secondary" size="compact" onClick={() => setUseWhenAccepted(true)}>accept</Button>
              </div>
            )
          )}
        </div>

        <div className="grid grid-cols-1 gap-lg sm:grid-cols-2">
          <div className="flex flex-col gap-xs">
            <span className="font-mono text-label uppercase text-fg-faint">tier</span>
            <RadioGroup name="tier" options={TIER_OPTIONS} value={tier} onChange={setTier} />
          </div>
          <div className="flex flex-col gap-xs">
            <span className="font-mono text-label uppercase text-fg-faint">mandate</span>
            <RadioGroup name="mandate" options={MANDATE_OPTIONS} value={mandate} onChange={setMandate} />
          </div>
        </div>

        <div className="flex items-center gap-sm">
          <span className="font-mono text-label uppercase text-fg-faint">slot</span>
          <Tag verbatim>
            {slot}
          </Tag>
          {slot === '—' && (
            <span className="font-mono text-label text-fg-faint">off the spine — correct for this pair, not an error</span>
          )}
        </div>

        <div className="flex flex-col gap-xs">
          <span className="font-mono text-label uppercase text-fg-faint">permissions ceiling</span>
          <span className="font-mono text-label text-fg-faint">the widest mode it may run under — never wider than yours</span>
          <RadioGroup name="permissions ceiling" options={ceilingOptions(mandate)}
            value={ceiling || defaultCeiling(mandate)}
            onChange={(v) => setCeiling(v === defaultCeiling(mandate) ? '' : v)} />
        </div>

        <ChipField label="products" values={products} onChange={setProducts} placeholder="+ add a product" />
        <ChipField label="tools" values={tools} onChange={setTools} placeholder="+ add a tool" />
        <ChipField label="integrations" values={integrations} onChange={setIntegrations} placeholder="+ add an integration" />
        <ChipField label="skills" values={skills} onChange={setSkills} placeholder="+ add a skill" />

        <div className="flex flex-col gap-xs">
          <span className="font-mono text-label uppercase text-fg-faint">body</span>
          <span className="font-mono text-label text-fg-faint">inlined into a worker's system prompt on spawn</span>
          <div className="h-64 overflow-hidden rounded-md border border-edge">
            <MonacoEditField text={body} onChange={setBody} language="markdown" />
          </div>
        </div>

        {why && <ValidationRefusal message={why} />}

        <div className="flex items-center gap-sm">
          <Button pending={creating} variant="primary" disabled={!canCreate} onClick={create}>
            {creating ? 'creating…' : 'create'}
          </Button>
          <Button variant="ghost" onClick={() => navigate('/extensions/agents')}>cancel</Button>
        </div>
      </div>
    </Page>
  );
}
