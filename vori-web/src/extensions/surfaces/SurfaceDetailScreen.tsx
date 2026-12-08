import { Page } from '../../components/Page';
import { Presence } from '../../components/Presence';
import { pendingAct } from '../../components/pendingAction';
/**
 * `/extensions/surfaces/:slug` — the Surfaces detail screen (task 24
 * `surfaceui`). Two halves, per decision 12: above, the READ-ONLY,
 * syntax-highlighted source (`SourceView`) — no edit affordance of any
 * kind anywhere on this screen, not a textarea, not Monaco, not
 * `contentEditable`; below, the surface rendered with its own sample data
 * through the exact same `SurfaceFrame`/`ComponentRenderer` path the
 * scratchpad mounts for a live push — one renderer, both modes, never a
 * fork. Refining the surface's actual content happens in the designer,
 * one click away; this screen is for looking.
 */
import { Pencil, Smartphone, Trash2, TriangleAlert } from 'lucide-react';
import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import type { Component } from 'vori-types';
import { Breadcrumb } from '../../app/crumbs';
import { Button } from '../../components/Button';
import { NotWired } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { connection } from '../../connection/connection';
import { useServerQuery } from '../../connection/query';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ComponentRenderer } from '../../scratchpad/renderers';
import { ExtensionDetail } from '../shared/ExtensionDetail';
import { EnableToggle } from '../shared/EnableToggle';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import { SourceView } from './SourceView';
import { ICON } from '../../components/icons'

interface SurfaceEnvelope {
  name?: string;
  use_when?: string;
  template?: string;
  styles?: string;
  notes?: string;
}

export function SurfaceDetailScreen() {
  const { slug = '' } = useParams();
  const navigate = useNavigate();
  const row = useExtensions((s) => s.data.surfaces?.find((r) => r.slug === slug));
  const wired = useWired({ slices: ['extensions'], queries: ['ext.read', 'ext.surface_render'] });
  const [why, setWhy] = useState('');
  const [confirmingDelete, setConfirmingDelete] = useState(false);

  const read = useServerQuery<{ envelope: SurfaceEnvelope }>(
    'ext.read', { kind: 'surface', slug }, { enabled: wired.wired && Boolean(slug) });
  const preview = useServerQuery<{ component: Component; warning: string | null }>(
    'ext.surface_render', { slug }, { enabled: wired.wired && Boolean(slug) });

  if (!wired.wired) return <NotWired what="extensions · surfaces · detail" />;
  if (!row) {
    return (
      <Page natural>
        <Breadcrumb />
        <NotWired what={`extensions · surfaces · ${slug || 'unknown'} (no such surface)`} />
      </Page>
    );
  }

  const problems = Array.isArray(row.problems) ? (row.problems as string[]) : [];

  return (
    <Page scroll>
      <div className="flex items-center gap-md">
        <Breadcrumb />
        <InfoIcon surface="extensions-surfaces" />
        <span className="flex-1" />
        <Button variant="secondary" size="compact" onClick={() => navigate(`/extensions/surfaces/${slug}/design`)}>
          <span className="flex items-center gap-xs"><Pencil size={ICON.inline} strokeWidth={1.5} /> refine in designer</span>
        </Button>
      </div>

      {why && <ValidationRefusal message={why} />}

      <ExtensionDetail
        name={row.name}
        useWhen={row.use_when}
        headerExtra={(
          <div className="flex flex-wrap items-center gap-md">
            <EnableToggle
              label={row.name}
              enabled={row.enabled}
              onToggle={(next) => {
                connection.act(next ? 'surface_enable' : 'surface_disable', { slug },
                  (ok, r) => setWhy(ok ? '' : r));
              }}
            />
            {row.phone_fit === false && (
              <Tooltip content="this surface's own sample doesn't fit a phone screen">
                <span className="flex items-center gap-2xs font-mono text-label text-fg-faint">
                  <Smartphone size={ICON.micro} strokeWidth={1.5} /> doesn't fit a phone
                </span>
              </Tooltip>
            )}
            {problems.length > 0 && (
              <Tooltip content={problems[0]}>
                <span className="flex items-center gap-2xs font-mono text-label" style={{ color: 'var(--error)' }}>
                  <TriangleAlert size={ICON.micro} strokeWidth={1.5} /> {problems.length === 1 ? '1 problem' : `${problems.length} problems`}
                </span>
              </Tooltip>
            )}
            <span className="flex-1" />
            {confirmingDelete ? (
              <span className="flex items-center gap-sm">
                <span className="font-mono text-body text-fg-faint">delete this surface?</span>
                <Button variant="danger" size="compact" onClick={() => { return pendingAct('surface_delete', { slug }, (ok, r) => {
                    if (!ok) { setWhy(r); setConfirmingDelete(false); return; }
                    navigate('/extensions/surfaces');
                  });
                }}>yes, delete</Button>
                <Button variant="ghost" size="compact" onClick={() => setConfirmingDelete(false)}>cancel</Button>
              </span>
            ) : (
              <Button variant="ghost" size="compact" onClick={() => setConfirmingDelete(true)}>
                <span className="flex items-center gap-xs"><Trash2 size={ICON.inline} strokeWidth={1.5} /> delete</span>
              </Button>
            )}
          </div>
        )}
      >
        <div className="flex flex-col gap-lg">
          <SourceView
            template={read.data?.envelope.template ?? ''}
            styles={read.data?.envelope.styles ?? ''}
          />
          <div>
            <div className="mb-2xs font-mono text-label uppercase text-fg-faint">preview · its own sample data</div>
            <Presence>{preview.data?.warning && (
              <div className="mb-sm font-mono text-body" style={{ color: 'var(--error)' }}>
                {preview.data.warning}
              </div>
            )}</Presence>
            <div className="min-h-64 overflow-hidden rounded-md border border-line">
              {preview.data?.component
                ? <ComponentRenderer obj={preview.data.component} />
                : <div className="p-lg font-mono text-body text-fg-faint">rendering…</div>}
            </div>
          </div>
        </div>
      </ExtensionDetail>
    </Page>
  );
}
