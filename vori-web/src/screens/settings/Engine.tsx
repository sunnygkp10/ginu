import { InlineAlert } from '../../components/InlineAlert';
import { Page } from '../../components/Page';
import { Card } from '../../components/Card';
import { SectionHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
import { pendingAct } from '../../components/pendingAction';
import { Button } from '../../components/Button';
import { PendingButton } from '../../components/PendingButton';
/** Engine settings retain the served UI's CLI / Workers / Runtime tabs.
 * Panels stay mounted so navigation never discards drafts or repeats discovery.
 * All saved values and platform IDs come from the settings slice. */
import { ArrowUpRight, Check, Cpu, Minus, Pin, RefreshCw, Terminal, Users, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { Component, MachineAudioServiceRow, MachineRoleRow, MachineServiceValue, SettingsSlice } from 'vori-types';
import { inDesktopShell, tauriCore, useAttachedExternal } from '../../app/desktop';
import { ago } from '../../app/format';
import { ErrorBoundary } from '../../components/ErrorBoundary';
import { ModelSelect, useEngineModels } from '../../components/ModelSelect';
import { Dropdown } from '../../components/Dropdown';
import { NotWired, NotWiredButton } from '../../components/NotWired';
import { Segmented } from '../../components/Segmented';
import { connection } from '../../connection/connection';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { markUserGesture, useLocalScratchpadOwner } from '../../scratchpad/occupant';
import { ScratchpadColumn, ScratchpadSheet, useScratchpadPanel } from '../../scratchpad/panel';
import { useExtensions, useMachine, useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { EngineRules } from './EngineRules';
import { GROUP_MEASURE } from './shared';
import './engine.css';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'
import { partLabel } from './engineParts';
import { EngineSwitchBanner } from './EngineSwitchBanner';

/** `session.log {lines}` (§3.6) and the shell's own fallback both cap
 *  here — the last 200 lines is the whole of what either side is asked
 *  to keep, so there is nothing to paginate. */
const SESSION_LOG_LINES = 200;

const ENGINE_TABS = ['CLI', 'Workers', 'Rules', 'Diagnostics'] as const;
const ENGINE_TIERS = ['light', 'standard', 'deep'] as const;
/** Not a tier: the model the voice conversation runs on (`models.CONVERSATION`). */
const CONVERSATION_ROW = 'conversation';
const ENGINE_ROWS = [CONVERSATION_ROW, ...ENGINE_TIERS] as const;
type Engine = SettingsSlice['engine'];

function EngineSection({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return <section className="engine-section">
    <header className="flex flex-col gap-2xs">
      <SectionHeader>{title}</SectionHeader>
      <Presence>{note && <p className="text-body text-fg-muted">{note}</p>}</Presence>
    </header>
    <ErrorBoundary surface={title} compact>{children}</ErrorBoundary>
  </section>;
}

function Notice({ children, error = false }: { children: React.ReactNode; error?: boolean }) {
  if (error) return <InlineAlert tone="error" bare className="engine-notice">{children}</InlineAlert>;
  return <div role="status" className="engine-notice text-body text-fg-muted"><span>{children}</span></div>;
}

/** One row of the engine table: a tier, or the conversation itself. The
 * model is a dropdown of everything the engine offers (`ModelSelect`);
 * picking one pins it, picking "recommended" unpins. A pin is never moved
 * by a refresh or a new recommendation — only by the person. */
function TierRow({ tier, row, engine, wired }: {
  tier: string; row: Engine['rows'][string]; engine: Engine; wired: boolean;
}) {
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  // Saved, but not in force yet — a `/model` choice for this session
  // outranks the row. Not an error, so not the error notice.
  const [info, setInfo] = useState<string | null>(null);
  const catalog = useEngineModels(engine.platform);
  const choices = engine.effort_choices?.[engine.platform] ?? [];
  const id = `engine-tier-${engine.platform}-${tier}`;
  const source = row.pinned ? 'pinned' : row.source === 'auto'
    ? engine.mapped_at ? `auto-mapped ${ago(engine.mapped_at)}` : 'auto-mapped' : 'recommended';
  const recommended = row.pinned ? row.default_model : row.alias ?? row.default_model;
  const save = (params: { alias?: string; effort?: string }) => {
    setPending(true);
    setNote(null);
    setInfo(null);
    connection.act('set_engine_row', { tier, ...params }, (ok, why, data) => {
      setPending(false);
      const extra = data as { warning?: string; notice?: string } | undefined;
      setNote(ok ? extra?.warning ?? null : why || 'Could not save this row. Try again.');
      setInfo(ok ? extra?.notice ?? null : null);
    });
  };
  return <div className="engine-tier">
    <div className="engine-tier-name">
      <span id={id} className="text-subhead font-medium text-fg">{tier}</span>
      <span className="flex items-center gap-xs text-body text-fg-muted">
        {row.pinned && <Pin size={ICON.inline} strokeWidth={1.5} role="img" aria-label="pinned" />}{source}
      </span>
      {tier === CONVERSATION_ROW && <span className="text-body text-fg-muted">runs the voice conversation</span>}
    </div>
    <div className="flex min-w-0 flex-col gap-sm">
      <ModelSelect aria-label={`${tier} model`} catalog={catalog} value={row.pinned ? row.alias : null}
        recommended={recommended} disabled={!wired || pending} onChange={(alias) => save({ alias })}
        size="touch" mono muted={!row.pinned} className="w-full" />
      {row.pinned && <Button type="button" disabled={!wired || pending} onClick={() => save({ alias: '' })}
        size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm self-start">unpin</Button>}
    </div>
    {choices.length > 0 && <label className="engine-effort flex min-w-0 flex-col gap-2xs">
      <span className="text-body text-fg-muted">reasoning</span>
      <Dropdown aria-label={`${tier} reasoning effort`} value={row.effort ?? ''} disabled={!wired || pending}
        onChange={(effort) => save({ effort })} size="touch" mono className="w-full"
        options={[
          { value: '', label: row.default_effort ? `${row.default_effort} (default)` : 'default' },
          ...(row.effort && !choices.includes(row.effort) ? [{ value: row.effort, label: `${row.effort} (unavailable)`, disabled: true }] : []),
          ...choices.map((effort) => ({ value: effort, label: effort })),
        ]} />
    </label>}
    {tier !== CONVERSATION_ROW && <AgentOverrideLine tier={tier} />}
    <Presence>{row.missing && <div className="engine-tier-note"><Notice error>
      {engine.platform} no longer offers {row.alias}. Running {row.model ?? 'the recommended model'} until you pick another; your pin comes back if the model does.
    </Notice></div>}</Presence>
    <Presence>{note && <div className="engine-tier-note"><Notice error>{note}</Notice></div>}</Presence>
    <Presence>{info && <div className="engine-tier-note"><Notice>{info}</Notice></div>}</Presence>
  </div>;
}

/** Under each tier, always: how many agents at that tier carry their own
 * model override (`vori/agent_models.py`), or the invitation to set one.
 * Either way it opens the Agents page filtered to this tier with every
 * override line open — the override lives on the agent, not here. */
function AgentOverrideLine({ tier }: { tier: string }) {
  const navigate = useNavigate();
  const agents = useExtensions((s) => s.data.agents) ?? [];
  const overrides = useSettings((s) => s.data.engine?.agent_overrides) ?? {};
  const count = agents.filter((a) => (a as { tier?: string }).tier === tier && overrides[a.slug]).length;
  return <div className="engine-tier-note">
    <Button type="button" onClick={() => navigate(`/extensions/agents?tier=${tier}&override=open`)}
      size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">
      {count === 0 ? 'Set a model per agent' : `${count} agent${count === 1 ? '' : 's'} override${count === 1 ? 's' : ''} this`}
      <ArrowUpRight size={ICON.inline} aria-hidden="true" />
    </Button>
  </div>;
}

/** One worker tier's platform choice — same `.engine-tier` shape as
 * `TierRow` above, a select in place of the alias input since the axis
 * here is which CLI, not which model. Blank means inherited, deliberately
 * distinct from picking the CLI's own id: the row must be able to say "no
 * opinion" even when that opinion would currently resolve to the same
 * platform a person could also select by name. */
function WorkerTierRow({ tier, value, resolved, engine, wired }: {
  tier: string; value: string; resolved: { platform: string; fallback: string | null } | undefined;
  engine: Engine; wired: boolean;
}) {
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const availability = new Map((engine.availability ?? []).map((row) => [row.id, row]));
  const resolvedLabel = resolved ? availability.get(resolved.platform)?.label ?? resolved.platform : null;
  return <div className="engine-tier">
    <div className="engine-tier-name">
      <span id={`worker-tier-${tier}`} className="text-subhead font-medium text-fg">{tier}</span>
      <span className="text-body text-fg-muted">{value ? 'yours' : 'inherited'}</span>
    </div>
    <div className="min-w-0">
      <Dropdown aria-labelledby={`worker-tier-${tier}`} value={value} disabled={!wired || pending}
        onChange={(platform) => {
          setPending(true);
          setNote(null);
          connection.act('set_worker_engine_row', { tier, platform }, (ok, why) => {
            setPending(false);
            if (!ok) setNote(why || 'Could not save this tier. Try again.');
          });
        }} size="touch" mono className="w-full"
        options={[
          { value: '', label: resolvedLabel ? `same as the CLI engine (${resolvedLabel})` : 'same as the CLI engine' },
          ...engine.platforms.map((id) => ({ value: id, label: availability.get(id)?.label ?? id })),
        ]} />
      <Presence>{resolved?.fallback && <div className="engine-tier-note"><Notice error>{resolved.fallback}</Notice></div>}</Presence>
      <Presence>{note && <div className="engine-tier-note"><Notice error>{note}</Notice></div>}</Presence>
    </div>
  </div>;
}

/** Settings > Engine > Workers > Worker engine: inherit the CLI platform
 * above by default (inheritance reads as inheritance,
 * never a duplicated copy of the same values), or override it and mix
 * platforms per tier. Mirrors "Models by tier"'s shape on purpose: same
 * tier rows, same card language, because the two controls are one system —
 * which CLI does the work — read from two angles. */
function WorkerEngine() {
  const engine = useSettings((s) => s.data.engine);
  const overrideWired = useWired({ acts: ['set_worker_engine_override'] });
  const rowWired = useWired({ acts: ['set_worker_engine_row'] });
  const [note, setNote] = useState<string | null>(null);
  if (!engine) return <NotWired what="the worker engine" />;
  const worker = engine.worker;
  if (!worker) return null;   // an older backend: Workers still runs, just with no override control
  const availability = new Map((engine.availability ?? []).map((row) => [row.id, row]));
  const inheritsLabel = availability.get(worker.inherits_from)?.label ?? worker.inherits_from;
  return <div className="flex flex-col gap-lg">
    <Card className="engine-cap">
      <div className="flex flex-col gap-2xs">
        <span className="text-subhead font-medium text-fg">customize per tier</span>
        <span className="text-body text-fg-muted">
          {worker.override ? 'tasks below pick their own platform' : `every task runs on ${inheritsLabel}, same as the CLI above`}
        </span>
      </div>
      <EnableToggle enabled={worker.override} label="customize worker engine per tier"
        disabled={!overrideWired.wired}
        onToggle={(next) => {
          setNote(null);
          connection.act('set_worker_engine_override', { override: next }, (ok, why) => {
            if (!ok) setNote(why || 'Could not change this. Try again.');
          });
        }} />
    </Card>
    {note && <Notice error>{note}</Notice>}
    <div hidden={!worker.override} className={worker.override ? 'engine-tiers' : 'hidden'}>
      <Presence>{engine.platforms.length > 1 && <div className="engine-tier-header text-label text-fg-muted" aria-hidden="true"><span>tier</span><span>platform</span></div>}</Presence>
      {ENGINE_TIERS.map((tier) => <WorkerTierRow key={tier} tier={tier} value={worker.tiers[tier] ?? ''}
        resolved={worker.resolved[tier]} engine={engine} wired={rowWired.wired} />)}
    </div>
  </div>;
}

export function EngineTable() {
  const engine = useSettings((s) => s.data.engine);
  const rowWired = useWired({ acts: ['set_engine_row'] });
  const platformWired = useWired({ acts: ['set_engine_platform'] });
  const remapWired = useWired({ acts: ['engine_remap'] });
  const statusWired = useWired({ acts: ['refresh_engine_status'] });
  const loginWired = useWired({ acts: ['cli_login'] });
  const [loggingIn, setLoggingIn] = useState<string | null>(null);
  const [loginNote, setLoginNote] = useState<string | null>(null);
  const [customizing, setCustomizing] = useState<string | null>(null);
  const [platformNote, setPlatformNote] = useState<string | null>(null);
  const [requested, setRequested] = useState<string | null>(null);
  const asked = useRef(false);
  const statusAsked = useRef(false);
  useEffect(() => {
    if (!remapWired.wired || asked.current) return;
    asked.current = true;
    connection.act('engine_remap', {});
  }, [remapWired.wired]);
  useEffect(() => {
    if (!statusWired.wired || statusAsked.current) return;
    statusAsked.current = true;
    connection.act('refresh_engine_status', {});
  }, [statusWired.wired]);
  if (!engine) return <NotWired what="the engine table" />;
  const availability = new Map((engine.availability ?? []).map((row) => [row.id, row]));
  const singleModel = engine.platform_models?.[engine.platform]?.single_model;
  const collapseTiers = Boolean(singleModel) && customizing !== engine.platform
    && !(engine.effort_choices?.[engine.platform]?.length)
    && !Object.values(engine.rows).some((row) => row.alias || row.effort);
  const mapping = engine.mapping;
  const catalog = engine.catalogs?.[engine.platform];
  const platformLabel = availability.get(engine.platform)?.label ?? engine.platform;
  const mappingRunning = mapping?.state === 'running';
  return <div className="flex flex-col gap-2xl">
    <Card className="engine-platform">
      <div className="flex items-start gap-md">
        <span className="engine-symbol"><Terminal size={ICON.nav} strokeWidth={1.5} aria-hidden="true" /></span>
        <div className="flex flex-col gap-2xs">
          <SectionHeader>Run with</SectionHeader>
          <p className="text-body text-fg-muted">The CLI for this conversation and its tasks.</p>
        </div>
      </div>
      <Dropdown aria-label="platform" value={engine.platform}
        disabled={!platformWired.wired || engine.platforms.length < 2}
        onChange={(platform) => {
          setPlatformNote(null);
          if (platform !== engine.platform) setRequested(platform);
          connection.act('set_engine_platform', { platform }, (ok, why) => {
            setRequested(null);
            if (!ok) setPlatformNote(why || 'Could not change platform. Try again.');
          });
        }} size="touch" mono className="max-w-full"
        options={engine.platforms.map((id) => {
          const status = availability.get(id);
          const reason = engine.platform_reasons?.[id];
          const suffix = reason ? ` — ${reason}` : status && (!status.installed || status.auth !== 'authenticated')
            ? ` — ${status.installed === null ? 'not checked' : !status.installed ? 'not installed' : status.auth === 'unauthenticated' ? 'sign in required' : 'status unknown'}` : '';
          return { value: id, label: `${status?.label ?? id}${suffix}`, disabled: Boolean(reason) };
        })} />
    </Card>
    {engine.fallback && <Notice>{engine.fallback}</Notice>}
    <EngineSwitchBanner engine={engine} requested={requested}
      labelOf={(id) => availability.get(id)?.label ?? id} />
    {platformNote && <Notice error>{platformNote}</Notice>}
    <section className="flex flex-col gap-md" aria-label="CLI access">
      <div className="flex flex-wrap items-center justify-between gap-sm">
        <h2 className="text-subhead font-medium text-fg">CLI access</h2>
        {statusWired.wired && <Button pending={engine.discovery?.running} disabled={engine.discovery?.running}
          onClick={() => pendingAct('refresh_engine_status', {})} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">
          <RefreshCw size={ICON.inline} aria-hidden="true" />{engine.discovery?.running ? 'Checking…' : 'Refresh status'}
        </Button>}
      </div>
      <div className="engine-access-grid">
        {(engine.availability ?? []).map((status) => {
          const out = status.installed === true && status.auth === 'unauthenticated';
          const signedIn = status.installed === true && status.auth === 'authenticated';
          return <div key={status.id} className="engine-access">
            <div className="flex flex-wrap items-center justify-between gap-sm">
              <span className="text-body font-medium text-fg">{status.label}</span>
              {status.id === engine.platform && <Tag>selected</Tag>}
            </div>
            <div className={`flex flex-wrap items-center gap-sm text-body ${out ? 'text-error' : 'text-fg-muted'}`}>
              {signedIn ? <Check size={ICON.inline} aria-hidden="true" className="text-ok" /> : <span className="h-1.5 w-1.5 rounded-pill bg-current" />}
              <span>{status.installed === null ? 'not checked' : !status.installed ? 'not installed' : signedIn ? 'signed in' : out ? 'sign in required' : 'auth unknown'}</span>
              {status.version && <span className="ml-auto break-all font-mono text-body text-fg-muted">{status.version}</span>}
            </div>
            {out && loginWired.wired && status.login && <Button pending={loggingIn === status.id} disabled={loggingIn === status.id}
              onClick={() => {
                setLoggingIn(status.id); return pendingAct('cli_login', { platform: status.id }, (ok, why) => {
                  setLoggingIn(null);
                  setLoginNote(why || (ok ? 'sign-in opened in a new shell' : 'could not open a shell'));
                });
              }} size="touch" variant="danger" className="inline-flex items-center justify-center gap-sm self-start">
              {loggingIn === status.id ? 'opening…' : 'sign in'}<ArrowUpRight size={ICON.inline} aria-hidden="true" />
            </Button>}
          </div>;
        })}
      </div>
      {loginNote && <Notice>{loginNote}</Notice>}
    </section>
    <EngineSection title="Models" note="Pick a model for the conversation and each tier. A model you pick is pinned: refresh and new recommendations never change it.">
      <Presence>{singleModel && <p className="text-body text-fg-muted">This platform declares {singleModel} for every tier and role.{!(engine.effort_choices?.[engine.platform]?.length) && ' Tier choice does not change the model or reasoning effort.'}</p>}</Presence>
      {collapseTiers && <Button onClick={() => setCustomizing(engine.platform)} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm self-start">customize tier models</Button>}
      <div hidden={collapseTiers} className={collapseTiers ? 'hidden' : 'engine-tiers'}>
        <Presence>{(engine.effort_choices?.[engine.platform]?.length ?? 0) > 0 && <div className="engine-tier-header text-label text-fg-muted" aria-hidden="true"><span>row</span><span>model</span><span>reasoning</span></div>}</Presence>
        {ENGINE_ROWS.map((tier) => engine.rows[tier] && <TierRow key={`${engine.platform}:${tier}`} tier={tier}
          row={engine.rows[tier]} engine={engine} wired={rowWired.wired} />)}
      </div>
      <Presence>{!singleModel && <Card className="engine-apex">
        <ArrowUpRight size={ICON.control} strokeWidth={1.5} aria-hidden="true" className="shrink-0 text-fg-muted" />
        <div className="flex min-w-0 flex-1 flex-col gap-2xs">
          <div className="flex flex-wrap items-baseline gap-x-md gap-y-2xs"><span className="text-subhead font-medium text-fg">apex</span>
            <span className="break-all font-mono text-body text-fg-muted">{engine.platform_models?.[engine.platform]?.apex ?? 'fable'}</span></div>
          <p className="text-body text-fg-muted">Escalation for one spawn. Ask for it when you need it.</p>
        </div>
      </Card>}</Presence>
      <div className="flex flex-wrap items-center justify-between gap-md">
        <span className="flex flex-col gap-2xs text-body text-fg-muted">
          {catalog && <span>{catalog.refreshing ? 'listing models…' : catalog.source === 'cli'
            ? `${catalog.models.length} models from ${platformLabel}'s own list${catalog.at ? `, checked ${ago(catalog.at)}` : ''}`
            : `Ginu's built-in list for ${platformLabel}`}</span>}
          <span>{engine.mapped_at ? `Last mapped ${ago(engine.mapped_at)}` : 'never mapped'}</span>
        </span>
        {remapWired.wired ? <Button pending={mappingRunning} disabled={mappingRunning} onClick={() => pendingAct('engine_remap', { force: true })}
          size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm"><RefreshCw size={ICON.inline} aria-hidden="true" />{mappingRunning ? 'mapping…' : 'refresh'}</Button>
          : <NotWiredButton label="refresh" />}
      </div>
      {catalog?.error && <Notice error>{catalog.error}</Notice>}
      {mapping?.state === 'failed' && mapping.note && <Notice error>{mapping.note}</Notice>}
      {mapping?.state === 'ok' && mapping.note && <Notice>{mapping.note}</Notice>}
    </EngineSection>
  </div>;
}

function WorkerCap() {
  const cap = useSettings((s) => s.data.worker_cap) ?? { current: 4, default: 4, min: 1, max: 4 };
  const wired = useWired({ acts: ['set_worker_cap'] });
  const step = (delta: number) => {
    const value = Math.min(cap.max, Math.max(cap.min, cap.current + delta));
    if (value !== cap.current) return pendingAct('set_worker_cap', { value });
  };
  return <div className="flex flex-col gap-lg">
    <Card className="engine-cap">
      <div className="flex flex-col gap-2xs"><span className="text-subhead font-medium text-fg">at once</span>
        <span className="text-body text-fg-muted">default {cap.default}</span></div>
      <div className="flex items-center gap-xl">
        <PendingButton aria-label="Decrease worker limit" disabled={!wired.wired || cap.current <= cap.min} onClick={() => step(-1)} className="engine-step text-body">−</PendingButton>
        <output aria-label="Worker limit" className="min-w-6 text-center font-mono text-display text-fg">{cap.current}</output>
        <PendingButton aria-label="Increase worker limit" disabled={!wired.wired || cap.current >= cap.max} onClick={() => step(1)} className="engine-step text-body">+</PendingButton>
      </div>
    </Card>
    {cap.current > cap.default && <Notice error>Above the default: every task spends tokens from the same budget as this conversation, and past a handful you won't be able to follow what all of them are doing.</Notice>}
  </div>;
}

type Health = 'healthy' | 'unhealthy' | 'unchecked';
const HEALTH_VIEW: Record<Health, { word: string; Icon: typeof Check; text: string }> = {
  healthy: { word: 'healthy', Icon: Check, text: 'text-fg' },
  unhealthy: { word: 'not healthy', Icon: X, text: 'text-error' },
  unchecked: { word: 'not checked', Icon: Minus, text: 'text-fg-muted' },
};

/** Health is read only from what the backend states: a warm-up pass that
 *  met or missed its budget, an echo-cancellation verdict that is `active`,
 *  `inactive`/`absent`. Anything else — a bare service name, an absent
 *  role, an `unverified` or unrecognised verdict — is "not checked": the
 *  backend made no claim, so none is made here. */
function cancellationHealth(verdict: string | undefined): Health {
  if (!verdict) return 'unchecked';
  if (verdict.startsWith('active')) return 'healthy';
  // A transport (phone/browser) holding the sink makes the local verdict moot; not a fault.
  if (verdict.startsWith('inactive (remote sink adopted)')) return 'unchecked';
  if (verdict.startsWith('inactive') || verdict.startsWith('absent')) return 'unhealthy';
  return 'unchecked';
}

/** Tick, cross or dash with its word — the mark never stands alone. */
function HealthMark({ health }: { health: Health }) {
  const v = HEALTH_VIEW[health];
  return <span className={`inline-flex items-center gap-sm text-body font-medium ${v.text}`}>
    <v.Icon size={ICON.control} strokeWidth={2} aria-hidden="true" />{v.word}
  </span>;
}

const NONE = <span className="text-fg-faint" aria-label="none">—</span>;
const ENGINE_COLUMNS = ['Part', 'What runs it', 'Where it runs', 'Speed vs budget', 'Health'] as const;
const AUDIO_COLUMNS = ['Part', 'What was found', 'Health'] as const;

/** A real table (ARIA grid of divs, so it can reflow): one column per fact,
 *  a header row naming each in plain words, health in its own last column.
 *  Under 620px of content it drops to two columns — the part and its
 *  health — with the other facts stacked beneath, each carrying its own
 *  label (the header row stays for assistive tech only). */
function DiagTable({ columns, label, children }: { columns: readonly string[]; label: string; children: React.ReactNode }) {
  return <div role="table" aria-label={label} className="engine-diag" data-cols={columns.length}>
    <div role="row" className="engine-diag-row engine-diag-head">
      {columns.map((c) => <div role="columnheader" key={c} className="text-label font-medium uppercase text-fg-muted">{c}</div>)}
    </div>
    {children}
  </div>;
}

function DiagCell({ label, children, className = '' }: { label: string; children: React.ReactNode; className?: string }) {
  return <div role="cell" className={`engine-diag-cell ${className}`}>
    <span className="engine-diag-label text-label uppercase text-fg-muted" aria-hidden="true">{label}</span>
    <div className="engine-diag-value">{children}</div>
  </div>;
}

/** One body row of the engine table. `absent` greys the row and replaces
 *  the facts with the reason; the other columns read as "none". */
function DiagRow({ part, what, where, speed, health, healthNote, absent }: {
  part: string; what?: React.ReactNode; where?: React.ReactNode; speed?: React.ReactNode;
  health: Health; healthNote?: React.ReactNode; absent?: string;
}) {
  return <div role="row" className="engine-diag-row" aria-disabled={absent ? 'true' : undefined}>
    <div role="rowheader" className={`engine-diag-part text-body ${absent ? 'text-fg-muted' : 'text-fg'}`}>{partLabel(part)}</div>
    <DiagCell label="What runs it">
      {absent ? <span className="text-body text-fg-faint">unavailable on this machine — {absent}</span>
        : <span className="text-body text-fg">{what ?? NONE}</span>}
    </DiagCell>
    <DiagCell label="Where it runs">{absent ? NONE : where ?? NONE}</DiagCell>
    <DiagCell label="Speed vs budget">{absent ? NONE : speed ?? NONE}</DiagCell>
    <DiagCell label="Health" className="engine-diag-health">
      <HealthMark health={health} />
      {healthNote && <span className="break-words text-body text-fg-muted">{healthNote}</span>}
    </DiagCell>
  </div>;
}

/** One inference role's row (platform-independence design §2.10, T1.9):
 * present shows the backend, its device and whether the warm-up pass met
 * its budget; absent shows the reason in place of a value and renders
 * disabled — there is no control here that would write anything. */
function RoleRow({ role, row }: { role: string; row: MachineRoleRow }) {
  if (row.absent) return <DiagRow part={role} health="unchecked" absent={row.absent} />;
  const health: Health = row.met === true ? 'healthy' : row.met === false ? 'unhealthy' : 'unchecked';
  const where = [row.device, row.adapter].filter(Boolean).join(' · ');
  const speed = row.budget_s != null && row.measured_s != null
    ? <>
      <span className="block font-mono text-body text-fg">{row.measured_s.toFixed(2)}s of {row.budget_s}s</span>
      <span className={`block text-body ${row.met ? 'text-fg-muted' : 'text-error'}`}>{row.met ? 'met' : 'missed'}</span>
    </> : undefined;
  return <DiagRow part={role} health={health}
    what={row.backend}
    where={where || row.tried_gpu ? <>
      {where && <span className="block text-body text-fg">{where}</span>}
      {row.tried_gpu && <span className="block break-words font-mono text-body text-fg-muted">tried {row.tried_gpu}</span>}
    </> : undefined}
    speed={speed} />;
}

/** T3.7, design §2.9's last paragraph: the STT model-tier switch. Reads
 * `MachineSlice.model_tier` — absent until this machine has measured once
 * — and offers the one live control this row has: a fresh pass, right
 * now, against whatever backend is already loaded. `pending` is local and
 * optimistic; the real outcome (and every later change, including one
 * this session never asked for — the accelerated component appearing at
 * boot) arrives reactively on the slice, same as every other row here. */
/** `vori/inference/roles.py`'s `ASR_PASS_CEILING_S` — the pass time above
 *  which the tier steps down. */
const ASR_PASS_CEILING_S = 2.0;

/** `roles.ACCELERATED_DEVICES` — an STT backend on one of these is a GPU
 *  with a CPU candidate behind it, and the tier is not used while it serves. */
const ACCELERATED_DEVICES = new Set(['gpu', 'cuda']);

function ModelTierNote() {
  const modelTier = useMachine((s) => s.data.model_tier);
  const stt = useMachine((s) => s.data.roles?.stt);
  const wired = useWired({ acts: ['remeasure_model_tier'] });
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  if (!modelTier) return null;

  const remeasure = () => {
    markUserGesture();
    setNote(null);
    setPending(true);
    connection.act('remeasure_model_tier', {}, (ok, why) => {
      setPending(false);
      if (!ok) setNote(why || 'could not re-measure');
    });
  };

  const exempt = modelTier.reason === 'mac-exempt';
  // The verdict is read off the pass, not the tier's name: `small` is ct2's
  // step-down but the TOP of whisper_onnx's ladder.
  const ranOn = modelTier.measured_tier && modelTier.measured_tier !== modelTier.tier
    ? ` on ${modelTier.measured_tier}` : '';
  const onGpu = !!stt && !stt.absent && ACCELERATED_DEVICES.has(stt.device ?? '');
  const detail = onGpu
    ? 'not used while the graphics card serves'
    : exempt
    ? 'this machine never drops tier'
    : modelTier.measured_s != null
      ? `${modelTier.measured_s.toFixed(2)}s pass${ranOn}${modelTier.measured_s > ASR_PASS_CEILING_S ? ` — over the ${ASR_PASS_CEILING_S.toFixed(1)}s ceiling` : ''}`
      : 'no measurement yet';

  return <DiagRow part={`${partLabel('stt')} model tier`} health="unchecked"
    what={modelTier.tier}
    speed={<>
      <span className="block break-words font-mono text-body text-fg-muted">{detail}</span>
      <span className="mt-sm block">
        {wired.wired ? <Button pending={pending} disabled={pending} onClick={remeasure}
          size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">
          <RefreshCw size={ICON.inline} aria-hidden="true" />{pending ? 're-measuring…' : 're-measure'}
        </Button> : <NotWiredButton label="re-measure" />}
      </span>
      {note && <Notice error>{note}</Notice>}
    </>} />;
}

function isAbsentService(value: MachineServiceValue): value is { absent: string } {
  return typeof value === 'object' && value !== null && 'absent' in value;
}

function isAudioService(value: MachineServiceValue): value is MachineAudioServiceRow {
  return typeof value === 'object' && value !== null && 'implementation' in value;
}

/** One OS service's row (platform-independence design §2.10/§2.11, T2.10):
 * a plain string for the seven services with nothing more to say than
 * which implementation this machine runs; `{absent: reason}` renders the
 * same disabled shape `RoleRow` uses for an absent role — this is what
 * makes a Windows target's `terminal` row read "unavailable on this
 * machine — not available on Windows in this release" rather than simply
 * not existing. Audio is the one richer row: the implementation, the
 * device pair, the cancellation verdict and round-trip. */
function ServiceRow({ service, value }: { service: string; value: MachineServiceValue }) {
  if (isAbsentService(value)) return <DiagRow part={service} health="unchecked" absent={value.absent} />;
  if (isAudioService(value)) {
    return <DiagRow part={service} what={value.implementation}
      where={<span className="block break-words text-body text-fg">{value.input} → {value.output}</span>}
      speed={<span className="block font-mono text-body text-fg">{value.round_trip_ms}ms round trip</span>}
      health={cancellationHealth(value.cancellation)}
      healthNote={<>{value.cancellation}{value.verdict ? ` — ${value.verdict}` : ''}</>} />;
  }
  return <DiagRow part={service} what={value} health="unchecked" />;
}

/** §2.10's report, read from `MachineSlice.roles` and `.services` —
 * additive, so an older backend simply omits the keys rather than sending
 * empty ones; this renders that the same as "not reported" instead of an
 * empty table. Services (all eight, audio included) print after the
 * roles: §2.10 item 1 frames audio as one more row here, not a screen of
 * its own.
 *
 * `roles`, `services` and `model_tier` are three INDEPENDENT additive keys
 * and none of them may hide another. An earlier version returned early on
 * empty `roles` and took the measured tier verdict down with it, so a real
 * fact became invisible because a different key was missing. Read each key
 * on its own — that is the rule for this whole screen. */
function EngineOnThisMachine() {
  const roles = useMachine((s) => s.data.roles);
  const services = useMachine((s) => s.data.services);
  const roleEntries = roles ? Object.entries(roles) : [];
  const serviceEntries = services ? Object.entries(services) : [];
  if (roleEntries.length === 0 && serviceEntries.length === 0) return <>
    <Notice>Not reported by this backend.</Notice>
    <DiagTable columns={ENGINE_COLUMNS} label="Engine on this machine"><ModelTierNote /></DiagTable>
  </>;
  return <DiagTable columns={ENGINE_COLUMNS} label="Engine on this machine">
    {roleEntries.map(([role, row]) => <RoleRow key={role} role={role} row={row} />)}
    {serviceEntries.map(([service, value]) => <ServiceRow key={service} service={service} value={value} />)}
    <ModelTierNote />
  </DiagTable>;
}

/** platform-independence T2.9, design §2.11.5: echo cancellation is
 * verified fresh every launch, never assumed. `audio_health` is keyed by
 * whichever implementation last reported (its id, or `audio` when nothing
 * verified) — `watchdog` is a different fact (the frame path, not the
 * canceller) and is left off this list. Read-only: there is no control
 * here yet, only what was found. */
function AudioHealth() {
  const audioHealth = useMachine((s) => s.data.audio_health);
  const entries = audioHealth
    ? Object.entries(audioHealth).filter(([component]) => component !== 'watchdog')
    : [];
  if (entries.length === 0) return <Notice>Not reported by this backend.</Notice>;
  return <DiagTable columns={AUDIO_COLUMNS} label="Audio">
    {entries.map(([component, verdict]) => <div role="row" className="engine-diag-row" key={component}>
      <div role="rowheader" className="engine-diag-part text-body text-fg">{partLabel(component)}</div>
      <DiagCell label="What was found"><span className="text-body text-fg">{verdict || 'not yet checked'}</span></DiagCell>
      <DiagCell label="Health" className="engine-diag-health"><HealthMark health={cancellationHealth(verdict)} /></DiagCell>
    </div>)}
  </DiagTable>;
}

/** app-owns-session design §3.6: the one place this build can act on the
 *  running process itself, not just its settings. *Restart session* is
 *  the shell's own door (`invoke('restart_session')`) and has none in a
 *  browser tab; *Show log* asks the session directly over the socket and
 *  only falls back to the shell's copy of the file when that fails —
 *  which is also the only path left once the session is down. */
function SessionSection({ push }: { push: (obj: Component) => void }) {
  const attachedExternal = useAttachedExternal();
  const desktop = inDesktopShell();
  const [restarting, setRestarting] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [loadingLog, setLoadingLog] = useState(false);

  const restart = () => {
    setNote(null);
    setRestarting(true);
    tauriCore()!.invoke('restart_session')
      .catch((err) => setNote(err instanceof Error ? err.message : String(err)))
      .finally(() => setRestarting(false));
  };

  const showLog = async () => {
    markUserGesture();
    setLoadingLog(true);
    let lines: string[] = [];
    try {
      const res = await connection.query<{ lines: string[]; missing: boolean }>(
        'session.log', { lines: SESSION_LOG_LINES },
      );
      if (!res.missing) lines = res.lines;
    } catch {
      // not connected — the session is down or this page never reached it
    }
    if (lines.length === 0 && desktop) {
      const fallback = await tauriCore()!.invoke('session_log_tail', { lines: SESSION_LOG_LINES }).catch(() => null);
      if (Array.isArray(fallback)) lines = fallback as string[];
    }
    push({ type: 'code', title: 'session.log', text: lines.length ? lines.join('\n') : 'nothing to show yet' });
    setLoadingLog(false);
  };

  return <EngineSection title="Session" note="Restart the running process, or read what it just wrote.">
    {desktop && attachedExternal && <Notice>This session was started from a terminal — restart it there.</Notice>}
    <div className="flex flex-wrap gap-md">
      {desktop && <Button pending={restarting} disabled={attachedExternal || restarting} onClick={restart} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm">
        {restarting ? 'restarting…' : 'restart session'}
      </Button>}
      <Button pending={loadingLog} disabled={loadingLog} onClick={showLog} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm">
        {loadingLog ? 'opening…' : 'show log'}
      </Button>
    </div>
    {note && <Notice error>{note}</Notice>}
  </EngineSection>;
}

export function EngineGroup() {
  const settings = useSettings((s) => s.data);
  const [tab, setTab] = useState<typeof ENGINE_TABS[number]>('CLI');
  // Session's Show log (§3.6) is the one control on this page that opens
  // the scratchpad shell — Work and the agent detail pages are the only
  // other hosts, and each hosts its own local (page-scoped) owner rather
  // than reaching for Home's global one, same reasoning as theirs.
  const owner = useLocalScratchpadOwner();
  const shell = useScratchpadPanel(owner);
  return (
    <Page className={GROUP_MEASURE}
          header={{ info: <InfoIcon surface="engine" />, description: 'Choose what runs the work, and how much it can take on.' }}>
      <div className="grid min-h-0 flex-1"
           style={{ gridTemplateColumns: shell.columns, gridTemplateRows: 'minmax(0, 1fr)', transition: shell.transition }}>
        <div className="engine-screen min-h-0 overflow-y-auto">
          <Segmented options={ENGINE_TABS} value={tab} onChange={setTab} variant="underline"
            tabs={{ id: 'engine', label: 'Engine settings' }} />
          <div className="vori-tab-stack">{ENGINE_TABS.map((name) => <div key={name} id={`engine-panel-${name}`} role="tabpanel" aria-labelledby={`engine-tab-${name}`}
            tabIndex={0} hidden={tab !== name} className="engine-panel vori-tab">
            {name === 'CLI' ? <EngineTable /> : name === 'Workers' ? <>
              <EngineSection title="Worker capacity" note="How many tasks may run together. Changes apply immediately."><WorkerCap /></EngineSection>
              <EngineSection title="Worker engine" note="Which CLI spawned tasks run on. Inherits the CLI engine above until you override it.">
                <WorkerEngine />
              </EngineSection>
              <EngineSection title="Model overrides" note="Set in the environment Ginu starts with. Read-only here.">
                <div className="engine-access-grid">
                  {([{ title: 'Session', icon: Cpu, value: settings.model, where: 'VORI_MODEL' },
                    { title: 'Workers', icon: Users, value: settings.worker_model, where: 'VORI_WORKER_MODEL' }]).map(({ title, icon: Icon, value, where }) =>
                    <div className="engine-access" key={where}><Icon size={ICON.nav} strokeWidth={1.5} className="text-fg-muted" aria-hidden="true" />
                      <h3 className="text-subhead font-medium text-fg">{title}</h3>
                      <p className="break-all font-mono text-body text-fg">{value || 'the resolved default'}</p>
                      <p className="break-all font-mono text-body text-fg-muted">{where}</p>
                    </div>)}
                </div>
              </EngineSection>
            </> : name === 'Rules' ? <>
              <EngineSection title="Learned rules" note="How the main conversation should work, per engine — learned when you correct the same thing twice, or written here. Added after the core instructions; they can never change permissions or consent. Changes apply from the next new conversation.">
                <EngineRules />
              </EngineSection>
            </> : <>
              <SessionSection push={owner.local.getState().push} />
              <EngineSection title="Engine on this machine" note="What actually loaded here at startup, and its measured warm-up pass. Addressing shows unavailable when this platform has no local classifier. Below the roles, every OS service this machine uses — audio's implementation, device pair and cancellation verdict, and each other service's name or its reason for being unavailable here.">
                <EngineOnThisMachine />
              </EngineSection>
              <EngineSection title="Audio" note="Echo cancellation, checked fresh at every launch — never assumed working.">
                <AudioHealth />
              </EngineSection>
            </>}
          </div>)}</div>
        </div>
        <ScratchpadColumn shell={shell} />
      </div>
      <ScratchpadSheet shell={shell} full label="back to Engine settings" />
    </Page>
  );
}
