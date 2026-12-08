import { Page } from '../../components/Page';
import { Presence } from '../../components/Presence';
import { pendingAct } from '../../components/pendingAction';
/**
 * `/extensions/surfaces/:slug/design` — the Surfaces designer (task 24
 * `surfaceui`). A conversation panel beside the live preview: this is the
 * one screen where a surface's actual content — its template and styles —
 * changes, and per decision 12 it changes by talking to Ginu, never by
 * typing markup here. The panel is the app's own conversation
 * (`Conversation`/`InputRow`, the same pair the floating bar's popover
 * uses elsewhere — one conversation, not a second scoped copy of it):
 * every message that lands re-fills and re-renders through the task 20/22
 * pipeline (`ext.surface_render`, invalidated the moment the vault write
 * lands), so the preview beside it updates after every accepted change.
 *
 * The Save control here is deliberately narrow: name and use-when only,
 * through the screen's own `surface_edit` act, so a rename or a rewritten
 * use-when gets synchronous ok/refusal feedback via `ValidationRefusal` —
 * never a silent no-op. A conversational edit that fails task 21's check
 * (a `<script>`, an untokened colour) is refused by the model's own
 * `ext surface edit` call and Ginu says so back in the transcript, which
 * is what "never a swallowed error" means on a screen whose actual
 * authoring channel is the conversation, not this form.
 */
import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import type { Component } from 'vori-types';
import { Breadcrumb } from '../../app/crumbs';
import { Button } from '../../components/Button';
import { TextField } from '../../components/Field';
import { NotWired } from '../../components/NotWired';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useServerQuery } from '../../connection/query';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ComponentRenderer } from '../../scratchpad/renderers';
import { Conversation } from '../../screens/home/Conversation';
import { InputRow } from '../../components/InputRow';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import { ROW_RULE } from '../../components/Divider';

export function SurfaceDesigner() {
  const { slug = '' } = useParams();
  const navigate = useNavigate();
  const row = useExtensions((s) => s.data.surfaces?.find((r) => r.slug === slug));
  const wired = useWired({ slices: ['extensions'], queries: ['ext.surface_render'] });
  const preview = useServerQuery<{ component: Component; warning: string | null }>(
    'ext.surface_render', { slug }, { enabled: wired.wired && Boolean(slug) });

  const [name, setName] = useState(row?.name ?? '');
  const [useWhen, setUseWhen] = useState(row?.use_when ?? '');
  const [why, setWhy] = useState('');
  const [saved, setSaved] = useState(false);

  if (!wired.wired) return <NotWired what="extensions · surfaces · designer" />;
  if (!row) {
    return (
      <Page natural>
        <Breadcrumb />
        <NotWired what={`extensions · surfaces · ${slug || 'unknown'} (no such surface)`} />
      </Page>
    );
  }

  const save = () => { return pendingAct('surface_edit', { slug, name: name.trim(), use_when: useWhen.trim() },
      (ok, r) => {
        if (!ok) { setWhy(r); setSaved(false); return; }
        setWhy(''); setSaved(true);
        setTimeout(() => setSaved(false), 1500);
      });
  };

  return (
    <Page className="overflow-hidden">
      <div className="flex items-center gap-md">
        <Breadcrumb />
        <InfoIcon surface="extensions-surfaces" />
        <span className="flex-1" />
        <Button variant="ghost" size="compact" onClick={() => navigate(`/extensions/surfaces/${slug}`)}>
          done — back to the surface
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-sm">
        <TextField value={name} onChange={(e) => setName(e.target.value)}
               placeholder="name" className="w-56" />
        <TextField value={useWhen} onChange={(e) => setUseWhen(e.target.value)}
               placeholder="use when" className="min-w-64 flex-1" />
        <Button variant="secondary" size="compact" onClick={save}>{saved ? 'saved' : 'save'}</Button>
      </div>
      {why && <ValidationRefusal message={why} />}

      <div className="flex min-h-0 flex-1 gap-lg">
        <div className="flex min-h-0 w-full max-w-sm flex-col gap-sm rounded-md border border-line">
          <div className={`flex shrink-0 items-center gap-sm px-md py-sm ${ROW_RULE.below}`}>
            <span className="font-mono text-label uppercase text-fg-faint">designing with Ginu</span>
          </div>
          <div className="flex min-h-0 flex-1 flex-col px-sm">
            <Conversation />
          </div>
          <div className={`shrink-0 p-sm ${ROW_RULE.above}`}>
            <InputRow compact />
          </div>
        </div>

        <div className="flex min-h-0 flex-1 flex-col gap-2xs">
          <div className="font-mono text-label uppercase text-fg-faint">live preview</div>
          <Presence>{preview.data?.warning && (
            <div className="font-mono text-body" style={{ color: 'var(--error)' }}>
              {preview.data.warning}
            </div>
          )}</Presence>
          <div className="min-h-0 flex-1 overflow-auto rounded-md border border-line">
            {preview.data?.component
              ? <ComponentRenderer obj={preview.data.component} />
              : <div className="p-lg font-mono text-body text-fg-faint">rendering…</div>}
          </div>
        </div>
      </div>
    </Page>
  );
}
