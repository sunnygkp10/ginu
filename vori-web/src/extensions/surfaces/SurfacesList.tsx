/**
 * `/extensions/surfaces` — the Surfaces list (task 24 `surfaceui`), built
 * from task 7's shared kit: `ExtensionList`/`ExtensionRow` for the
 * scaffold and rows, `EmptyState` for the zero case. Every row is a
 * surface's own `ExtensionRow`, with two kind-specific signals in its
 * badge slot the shared row has no opinion about: a phone glyph when the
 * surface's own sample doesn't fit a phone screen (`phone_fit`, computed
 * server-side against the stored sample — `surfaces.py`'s `_facade_row`)
 * and a warning triangle carrying the first advisory `problems()` entry
 * when there is one. "Used N times" reads `last_used_at`, which does not
 * exist on the wire yet (task 47) — it renders "0" until then, same as
 * every other not-yet-real count on this page reads zero honestly rather
 * than hiding the row.
 */
import { LayoutTemplate, Smartphone, TriangleAlert } from 'lucide-react';
import { Button } from '../../components/Button';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { ExtensionRow as ExtensionRowT } from 'vori-types';
import { Tooltip } from '../../components/Tooltip';
import { NotWired } from '../../components/NotWired';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ExtensionList } from '../shared/ExtensionList';
import { ExtensionRow } from '../shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { NewSurfaceCreate } from './NewSurfaceCreate';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

/** `vori/components.py`'s `VOCABULARY` — the built-in pushable component
 *  kinds that exist with no surface authored at all. Small and stable
 *  enough to restate here rather than adding a query for a constant; keep
 *  the two lists in step by hand if that file's set ever changes. */
const BUILTIN_VOCABULARY = [
  'code', 'panel', 'table', 'list', 'diff', 'diagram',
  'choice', 'permission', 'status', 'qr', 'markdown', 'image',
];

function PhoneGlyph() {
  return (
    <Tooltip content="this surface's own sample doesn't fit a phone screen">
      <Smartphone size={ICON.micro} strokeWidth={1.5} aria-label="doesn't fit a phone"
                 role="img" className="shrink-0 text-fg-faint" />
    </Tooltip>
  );
}

function ProblemGlyph({ problem }: { problem: string }) {
  return (
    <Tooltip content={problem}>
      <TriangleAlert size={ICON.micro} strokeWidth={1.5} aria-label="has a problem" role="img"
                     className="shrink-0" style={{ color: 'var(--error)' }} />
    </Tooltip>
  );
}

export function SurfacesList() {
  const navigate = useNavigate();
  const wired = useWired({ slices: ['extensions'] });
  const rows = useExtensions((s) => s.data.surfaces);
  const [creating, setCreating] = useState(false);

  if (!wired.wired) {
    return <NotWired what="extensions · surfaces (vault definitions index)" />;
  }

  const isEmpty = rows.length === 0;

  return (
    <div className="flex flex-col gap-md">
      {creating && <NewSurfaceCreate onClose={() => setCreating(false)} />}
      <ExtensionList
        actions={!creating && (
          <Button variant="primary" size="compact" onClick={() => setCreating(true)}>New surface</Button>
        )}
        isEmpty={isEmpty}
        emptyState={(
          <div className="flex flex-col gap-md">
            <EmptyState
              icon={<LayoutTemplate size={ICON.control} strokeWidth={1.5} />}
              message="no surfaces yet — markdown is the fallback, and it is a fine one"
              sayItHint="“make a renderer for test results”"
            />
            <div className="flex flex-wrap items-center justify-center gap-xs">
              {BUILTIN_VOCABULARY.map((k) => (
                <Tag key={k}>
                  {k}
                </Tag>
              ))}
            </div>
          </div>
        )}
      >
        {rows.map((row: ExtensionRowT) => {
          const problems = Array.isArray(row.problems) ? (row.problems as string[]) : [];
          // `last_used_at` is not on the wire yet (task 47) — 0 is the
          // honest count until it lands, not a placeholder for a real one
          const usedN = 0;
          return (
            <ExtensionRow
              key={row.slug}
              name={row.name}
              useWhen={row.use_when}
              products={row.products}
              modified={row.modified}
              updateAvailable={row.update_available}
              locked={row.system}
              enabled={row.enabled}
              onClick={() => navigate(`/extensions/surfaces/${row.slug}`)}
              badges={(
                <>
                  <span className="font-mono text-label text-fg-faint">used {usedN} times</span>
                  {Array.isArray(row.inputs) && row.inputs.length > 0 && row.inputs.map((f) => (
                    <Tag key={String(f)} verbatim>
                      {String(f)}
                    </Tag>
                  ))}
                  {row.phone_fit === false && <PhoneGlyph />}
                  {problems.length > 0 && <ProblemGlyph problem={problems[0]} />}
                </>
              )}
            />
          );
        })}
      </ExtensionList>
    </div>
  );
}
