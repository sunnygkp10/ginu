/**
 * One agent's model override (`vori/agent_models.py`),
 * for example a Codex user's designer on one GPT model and implementers on
 * another. The agent's tier is untouched and stays the portable default;
 * this is hidden behind a small `Model override` button so an agent with
 * none looks exactly as it did before.
 *
 * Open, it is ONE line — engine, then that engine's models
 * (`ModelSelect`, modelpick's catalog) with "use tier default" as the
 * blank — and ONE checkbox, `Always use this engine`, off by default:
 *
 * - off: the model applies only while the agent would run on that engine
 *   anyway; on any other engine it uses its tier;
 * - on: the agent always runs on that engine, whatever Ginu is on.
 *
 * Ticking it never takes effect directly: an inline confirmation names
 * the engine and model first, so nobody moves an agent to another CLI by
 * accident. Unticking needs none. Values sent are ids, never labels
 * (decision 0035); the server refuses anything the engine doesn't list.
 */
import { InlineAlert } from '../../components/InlineAlert';
import { useState } from 'react';
import type { AgentModelOverride as Override } from 'vori-types';
import { Button } from '../../components/Button';
import { ModelSelect, useEngineModels } from '../../components/ModelSelect';
import { Presence } from '../../components/Presence';
import { Tooltip } from '../../components/Tooltip';
import { connection } from '../../connection/connection';
import { useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { Tag } from '../../components/Tag';
import { Dropdown } from '../../components/Dropdown';
import { Card } from '../../components/Card';

/** The stored override for one agent, or undefined (none, or an older
 *  backend — either way the agent runs on its tier). */
export function useAgentOverride(slug: string): Override | undefined {
  return useSettings((s) => s.data.engine?.agent_overrides?.[slug]);
}

/** The small badge an overridden agent carries: the model's id, with the
 *  engine and `always` in the tooltip. Nothing renders without one. */
export function OverrideBadge({ slug }: { slug: string }) {
  const override = useAgentOverride(slug);
  if (!override) return null;
  const fallback = override.missing || (override.always && override.unavailable);
  return (
    <Tooltip content={`model override: ${override.model} on ${override.platform}${override.always ? ', always' : ' only'}${fallback ? ' — not available now, running its tier' : ''}`}>
      <Tag verbatim tone={fallback ? 'status' : 'neutral'} color="error">
        {override.model}
      </Tag>
    </Tooltip>
  );
}

export function ModelOverrideButton({ open, onToggle, label, text = 'Model override' }: { open: boolean; onToggle: () => void; label: string; text?: string }) {
  return (
    <Button variant="ghost" size="compact" className="hover:bg-hover hover:text-fg" aria-expanded={open} aria-label={`Model override for ${label}`}
      onClick={(event) => { event.stopPropagation(); onToggle(); }}>
      {text}
    </Button>
  );
}

export function ModelOverridePanel({ slug, name, tier }: { slug: string; name: string; tier: string }) {
  const engine = useSettings((s) => s.data.engine);
  const override = useAgentOverride(slug);
  const wired = useWired({ acts: ['set_agent_model'] }).wired;
  const [chosen, setChosen] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const platform = chosen ?? override?.platform ?? engine?.platform ?? '';
  const catalog = useEngineModels(platform);
  if (!engine) return null;

  const availability = new Map((engine.availability ?? []).map((row) => [row.id, row]));
  const label = (id: string) => availability.get(id)?.label ?? id;
  // Installed engines, plus whichever one an existing override names —
  // a choice made earlier must still show even if that CLI went away.
  const engines = engine.platforms.filter((id) => availability.get(id)?.installed !== false || id === override?.platform);
  const model = override && override.platform === platform ? override.model : null;
  const ginu = label(engine.platform);

  const send = (params: { model: string; always: boolean }) => {
    setPending(true);
    setNote(null);
    connection.act('set_agent_model', { slug, platform, ...params }, (ok, why) => {
      setPending(false);
      setConfirming(false);
      if (ok) setChosen(null);
      else setNote(why || 'Could not save this override. Try again.');
    });
  };

  const always = Boolean(override?.always);
  const id = `agent-override-${slug}`;
  return (
    <Card className="flex flex-col gap-sm">
      <div className="flex flex-wrap items-center gap-sm">
        <Dropdown aria-label={`${name} override engine`} value={platform} disabled={!wired || pending} mono
          onChange={(next) => { setChosen(next); setConfirming(false); }} className="w-auto"
          options={engines.map((p) => ({ value: p, label: label(p) }))} />
        <ModelSelect aria-label={`${name} override model`} catalog={catalog} value={model}
          recommended={null} blankLabel={`use tier default (${tier})`} disabled={!wired || pending}
          onChange={(next) => send({ model: next, always: false })} mono className="flex-1" />
      </div>

      <label className="flex items-start gap-sm" htmlFor={id}>
        <input id={id} type="checkbox" checked={always} disabled={!wired || pending || !model}
          onChange={(event) => {
            if (event.target.checked) setConfirming(true);
            else if (model) send({ model, always: false });
          }} className="mt-2xs shrink-0" />
        <span className="flex flex-col gap-3xs">
          <span className="text-body text-fg">Always use this engine</span>
          <span className="text-label text-fg-muted">
            {!model ? `Pick a model first. Until then ${name} runs its ${tier} tier on whatever engine Ginu uses.`
              : always ? `On: ${name} always runs on ${label(platform)}, even while Ginu uses another engine.`
              : `Off: ${model} is used only while Ginu runs on ${label(platform)}. On any other engine ${name} runs its ${tier} tier.`}
          </span>
        </span>
      </label>

      <Presence>{confirming && model && (
        <div role="alertdialog" aria-label="confirm always use this engine" className="flex flex-col gap-sm rounded-sm border border-edge p-md">
          <p className="text-body text-fg">
            {name} will always run on {label(platform)} ({model}), whatever engine Ginu is using{engine.platform !== platform ? ` — including now, while Ginu is on ${ginu}` : ''}. Continue?
          </p>
          <div className="flex gap-sm">
            <Button size="compact" variant="primary" disabled={pending} onClick={() => send({ model, always: true })}>Continue</Button>
            <Button size="compact" variant="ghost" disabled={pending} onClick={() => setConfirming(false)}>Cancel</Button>
          </div>
        </div>
      )}</Presence>

      <Presence>{override?.missing && (
        <InlineAlert tone="warning" bare>{label(override.platform)} no longer offers {override.model}. {name} runs its {tier} tier until you pick another; your choice comes back if the model does.</InlineAlert>
      )}</Presence>
      <Presence>{override && !override.missing && override.always && override.unavailable && (
        <InlineAlert tone="warning" bare>{override.unavailable}. {name} runs its {tier} tier on {ginu} until it can run there.</InlineAlert>
      )}</Presence>
      <Presence>{note && <InlineAlert tone="error" bare>{note}</InlineAlert>}</Presence>
    </Card>
  );
}
