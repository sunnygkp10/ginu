/** /work/products — one card per product (design §2). Archived products sit
 *  behind a toggle at the foot. Cards do not list projects. */
import { Box, Plus } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { WorkProduct, WorkProject } from 'vori-types';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { ICON } from '../../components/icons';
import { PageHeader } from '../../components/Header';
import { Tag } from '../../components/Tag';
import { InfoIcon } from '../../infopanel/InfoIcon';

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function ProductCard({ product: p, projects }: { product: WorkProduct; projects: WorkProject[] }) {
  const active = projects.filter((x) => x.product === p.slug && x.status === 'active').length;
  const repos = (p.artifacts ?? []).filter((a) => a.kind === 'repo').length;
  const blurb = (p.description ?? '').split('\n').filter((l) => !l.trim().startsWith('#'))
    .map((l) => l.replace(/^[>*\-\s]+/, '').trim()).find(Boolean) ?? '';
  return (
    <Card as={Link} to={`/work/products/${p.slug}`} dense className="flex h-full flex-col gap-xs transition hover:bg-hover-soft">
      <span className="flex items-center gap-sm">
        <Box size={ICON.control} strokeWidth={1.5} aria-hidden className="shrink-0 text-fg-muted" />
        <span className="min-w-0 flex-1 truncate text-subhead font-semibold text-fg">{p.name}</span>
        {p.status === 'archived' && <Tag className="shrink-0">Archived</Tag>}
      </span>
      <span className="truncate text-body text-fg-muted">{blurb || '\u00a0'}</span>
      <span className="truncate text-body text-fg-faint">{plural(active, 'active project')} · {plural(repos, 'repository', 'repositories')}</span>
    </Card>
  );
}

export function ProductsList({ products, projects, onCreate }: {
  products: WorkProduct[]; projects: WorkProject[]; onCreate: () => void;
}) {
  const [showArchived, setShowArchived] = useState(false);
  const live = products.filter((p) => p.status !== 'archived').sort((a, b) => a.name.localeCompare(b.name));
  const archived = products.filter((p) => p.status === 'archived').sort((a, b) => a.name.localeCompare(b.name));
  const shown = showArchived ? [...live, ...archived] : live;
  return (
    <div className="work-document vori-content-enter">
      <PageHeader info={<InfoIcon surface="work-products" />}
                  actions={<Button variant="primary" size="compact" onClick={onCreate}><span className="inline-flex items-center gap-xs"><Plus size={ICON.control} strokeWidth={1.5} aria-hidden />New product</span></Button>}>
        Products
      </PageHeader>
      {shown.length === 0 && <p role="status" className="text-body text-fg-muted">No active products. {archived.length > 0 ? 'Show archived to see shelved ones.' : ''}</p>}
      <ul className="grid grid-cols-1 gap-lg md:grid-cols-2 xl:grid-cols-3">
        {shown.map((p) => <li key={p.slug} className="min-w-0 [&>*]:h-full"><ProductCard product={p} projects={projects} /></li>)}
      </ul>
      {archived.length > 0 && (
        <div>
          <Button variant="ghost" size="compact" aria-pressed={showArchived} onClick={() => setShowArchived((v) => !v)}>
            {showArchived ? 'Hide archived' : `Show archived (${archived.length})`}
          </Button>
        </div>
      )}
    </div>
  );
}
