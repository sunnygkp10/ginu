/**
 * `/extensions/skills/:slug` (skillsui, task 18). The summary fields
 * (name, use-when, products, source, enabled) come off the `extensions`
 * slice — the same row the list already has, never re-fetched. The body
 * and the resource files beside `SKILL.md` are never on a row (design
 * §2.9: "a body is a query") and come from `ext.read`, the query task 6
 * already built and wired for every kind, extended here (`verbs.py`) to
 * carry a skill's `resources`.
 *
 * Editing a skill — the body, its products, its auto-update policy, or
 * deleting it — has no live verb wired onto this SCREEN. The verbs
 * themselves are real now: `ext skill create|edit|delete|enable|disable|
 * install|export|scan|adopt` dispatch from a running session (task 17's
 * `SkillVerbs`, wired into `on_ext` by `vori/extensions/verbs.py`), so the
 * ⓘ panel's "say them to vori" is true. The controls below still render
 * for real, in the position the design puts them, but disabled with the
 * app's one "not wired yet" affordance (`NotWiredButton`) rather than
 * either being left out or silently doing nothing on click.
 */
import { Page } from '../../components/Page';
import { Link, useParams } from 'react-router-dom';
import type { ExtensionRow as ExtensionRowData } from 'vori-types';
import { Breadcrumb } from '../../app/crumbs';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useServerQuery } from '../../connection/query';
import { ExtensionDetail } from '../../extensions/shared/ExtensionDetail';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { NotWired, NotWiredButton } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import MarkdownView from '../../scratchpad/MarkdownView';
import { useExtensions } from '../../store/slices';
import { Tag } from '../../components/Tag';
import { ROW_RULE } from '../../components/Divider';

interface SkillReadResult {
  path: string;
  body: string;
  modified: boolean | null;
  resources?: { path: string; size: number }[];
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function SourceStrip({ row }: { row: ExtensionRowData }) {
  const source = row.source;
  return (
    <div className="flex flex-wrap items-center gap-x-md gap-y-2xs font-mono text-body text-fg-faint">
      <span>
        {source
          ? `installed from ${source.kind}${source.url ? ` · ${source.url}` : ''}`
          : 'authored here — nothing to compare against'}
      </span>
      <span className="flex items-center gap-xs">
        auto-update: {row.auto_update}
        <Tooltip content="not wired to a backend yet">
          <span className="inline-flex"><NotWiredButton label="change" /></span>
        </Tooltip>
      </span>
    </div>
  );
}

function ProductsField({ products }: { products: string[] }) {
  return (
    <div className="flex flex-wrap items-center gap-xs">
      <span className="font-mono text-label uppercase text-fg-faint">products</span>
      {products.map((p) => (
        <Tag key={p}>
          {p}
        </Tag>
      ))}
      <NotWiredButton label="+ add" />
    </div>
  );
}

function DangerSection({ name }: { name: string }) {
  return (
    <div className="flex items-center justify-between gap-md rounded-md border px-lg py-md" style={{ borderColor: 'color-mix(in srgb, var(--error) 30%, var(--bg))' }}>
      <p className="text-body text-fg-muted">Delete <span className="text-fg">{name}</span> — removes it and every resource file beside it.</p>
      <NotWiredButton label="delete" />
    </div>
  );
}

export function SkillDetailScreen() {
  const { slug = '' } = useParams();
  const rows = (useExtensions((s) => s.data.skills) ?? []) as ExtensionRowData[];
  const row = rows.find((r) => r.slug === slug);
  const read = useServerQuery<SkillReadResult>('ext.read', { kind: 'skill', slug });

  if (!row) {
    return (
      <Page>
        <Breadcrumb />
        <p className="text-body text-fg-muted">
          No skill named <span className="font-mono">{slug}</span>.{' '}
          <Link to="/extensions/skills" style={{ color: 'var(--listening)' }}>back to skills</Link>
        </p>
      </Page>
    );
  }

  const resources = read.data?.resources ?? [];

  return (
    <Page scroll>
      <div className="flex items-center gap-md empty:hidden">
        <Breadcrumb />
        <InfoIcon surface="extensions-skills" />
      </div>

      <ExtensionDetail
        name={row.name}
        useWhen={row.use_when}
        headerExtra={
          <div className="flex flex-wrap items-center gap-md">
            <span className="flex items-center gap-sm font-mono text-label text-fg-faint">
              <Tooltip content="not wired to a backend yet">
                <span className="inline-flex"><EnableToggle enabled={row.enabled} onToggle={() => {}} disabled label={row.name} /></span>
              </Tooltip>
              {row.enabled ? 'enabled' : 'paused'}
            </span>
            {row.use_when && (
              <span className="font-mono text-label text-fg-faint">· most-edited field</span>
            )}
          </div>
        }
        sourceStrip={<SourceStrip row={row} />}
      >
        <div className="flex flex-col gap-xl">
          <ProductsField products={row.products} />

          <div className="flex flex-col gap-sm">
            <div className="flex items-center gap-sm">
              <span className="font-mono text-label font-semibold uppercase text-fg-faint">body</span>
              <span className="flex-1" />
              <Tooltip content="not wired to a backend yet">
                <span className="inline-flex cursor-not-allowed font-mono text-body text-fg-faint">edit ›</span>
              </Tooltip>
            </div>
            {read.data ? (
              <MarkdownView text={read.data.body} />
            ) : (
              <NotWired what="extensions · skill body (ext.read)" />
            )}
          </div>

          <div className="flex flex-col gap-sm">
            <span className="font-mono text-label font-semibold uppercase text-fg-faint">resources</span>
            {read.data ? (
              resources.length ? (
                <ul className="flex flex-col">
                  {resources.map((r) => (
                    <li key={r.path} className={`flex items-center gap-md py-xs font-mono text-body text-fg-muted last:after:hidden ${ROW_RULE.below}`}>
                      <span className="min-w-0 flex-1 truncate">{r.path}</span>
                      <span className="text-fg-faint">{formatSize(r.size)}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="font-mono text-body text-fg-faint">just SKILL.md — no resource files beside it</p>
              )
            ) : (
              <NotWired what="extensions · skill resources (ext.read)" />
            )}
          </div>

          <DangerSection name={row.name} />
        </div>
      </ExtensionDetail>
    </Page>
  );
}
