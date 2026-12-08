/** One engine's models as a dropdown — the reusable half of the engine
 * table's per-tier choice, kept out of the Settings page so any surface
 * that picks a model (per-agent overrides next) offers the same list the
 * same way. Options come from `settings.engine.catalogs[platform]`
 * (`vori/engine_models.py`), grouped by tier, cheapest first. Values are
 * model ids, never display names (decision 0035). */
import type { EngineModel, EngineModelCatalog } from 'vori-types';
import { useSettings } from '../store/slices';
import { Dropdown, type DropdownOption } from './Dropdown';
import type { ControlSize } from './Button';

const TIER_ORDER = ['light', 'standard', 'deep', 'apex', 'other'];

/** The catalog for one platform, or undefined from a backend that predates
 *  catalogs — callers fall back to whatever single model they already know. */
export function useEngineModels(platform: string | undefined): EngineModelCatalog | undefined {
  return useSettings((s) => (platform ? s.data.engine?.catalogs?.[platform] : undefined));
}

/** `[tier, models]` pairs in ladder order, empty tiers dropped. */
export function modelGroups(models: EngineModel[]): [string, EngineModel[]][] {
  const byTier = new Map<string, EngineModel[]>();
  for (const model of models) {
    const tier = TIER_ORDER.includes(model.tier) ? model.tier : 'other';
    byTier.set(tier, [...(byTier.get(tier) ?? []), model]);
  }
  return TIER_ORDER.filter((tier) => byTier.has(tier)).map((tier) => [tier, byTier.get(tier)!]);
}

export function ModelSelect({ catalog, value, recommended, blankLabel, onChange, disabled, className, size, mono, muted, ...aria }: {
  catalog: EngineModelCatalog | undefined;
  /** the pinned model id, or null when the row follows the recommendation */
  value: string | null;
  /** what the engine recommends — the blank option's label */
  recommended: string | null | undefined;
  /** replaces the blank option's whole label — an agent's override says
   *  "use tier default" there, not "recommended" */
  blankLabel?: string;
  /** a model id, or '' for "back to recommended" */
  onChange: (id: string) => void;
  disabled?: boolean;
  className?: string;
  size?: ControlSize;
  mono?: boolean;
  muted?: boolean;
  'aria-label'?: string;
  'aria-labelledby'?: string;
}) {
  const models = catalog?.models ?? [];
  const listed = new Set(models.map((m) => m.id));
  const options: DropdownOption[] = [
    { value: '', label: blankLabel ?? (recommended ? `recommended — ${recommended}` : 'recommended') },
    ...(value && !listed.has(value)
      ? [{ value, label: catalog?.authoritative ? `${value} (no longer offered)` : value }] : []),
    ...modelGroups(models).flatMap(([tier, group]) => group.map((m): DropdownOption => ({
      value: m.id, group: tier, title: m.description || undefined,
      label: `${m.id}${m.label && m.label.toLowerCase() !== m.id.toLowerCase() ? ` · ${m.label}` : ''}`,
    }))),
  ];
  return <Dropdown {...aria} value={value ?? ''} disabled={disabled} size={size} mono={mono} muted={muted}
    onChange={onChange} className={className} options={options} />;
}
