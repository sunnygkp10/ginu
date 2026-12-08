/** /work/projects — cards, a product filter, a status filter and a pager.
 *  Every control lives in the URL (?product, ?status, ?page) so a reload keeps
 *  the view (design §2). */
import { Plus, X } from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import type { WorkProduct, WorkProject } from 'vori-types';
import { Button } from '../../components/Button';
import { Dropdown } from '../../components/Dropdown';
import { PageHeader } from '../../components/Header';
import { Segmented } from '../../components/Segmented';
import { Tag } from '../../components/Tag';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { ICON } from '../../components/icons';
import { ProjectCard } from './ProjectCard';
import {
  STANDALONE, STATUS_FILTERS, STATUS_LABEL, filterProjects, pageFrom, pageOf, statusFilterFrom,
} from './projectList';

export function ProjectsList({ projects, products, active, onCreate }: {
  projects: WorkProject[]; products: WorkProduct[]; active: string; onCreate: (product: string) => void;
}) {
  const [params, setParams] = useSearchParams();
  const status = statusFilterFrom(params.get('status'));
  const product = params.get('product') ?? '';
  const requested = pageFrom(params.get('page'));
  // a filter change always goes back to page 1; only the pager sets ?page
  const set = (patch: Record<string, string>) => {
    const next = new URLSearchParams(params);
    next.delete('page');
    for (const [k, v] of Object.entries(patch)) { if (v) next.set(k, v); else next.delete(k); }
    setParams(next);
  };
  const setPage = (n: number) => {
    const next = new URLSearchParams(params);
    if (n <= 1) next.delete('page'); else next.set('page', String(n));
    setParams(next);
  };
  const rows = filterProjects(projects, { status, product });
  const { rows: shown, page, pages } = pageOf(rows, requested);
  const nameOf = (slug: string) => products.find((x) => x.slug === slug)?.name;
  const chipName = product === STANDALONE ? 'Standalone' : nameOf(product) ?? product;
  const filtered = status !== 'active' || product !== '';

  return (
    <div className="work-document vori-content-enter">
      <PageHeader info={<InfoIcon surface="work-projects" />}
                  actions={<Button variant="primary" size="compact" onClick={() => onCreate(product && product !== STANDALONE ? product : '')}><span className="inline-flex items-center gap-xs"><Plus size={ICON.control} strokeWidth={1.5} aria-hidden />New project</span></Button>}>
        Projects
      </PageHeader>
      <div className="flex flex-wrap items-center gap-md">
        <Dropdown aria-label="Product" value={product} onChange={(v) => set({ product: v })} className="w-auto"
                  options={[
                    { value: '', label: 'All products' },
                    { value: STANDALONE, label: 'Standalone' },
                    ...products.filter((x) => x.status !== 'archived' || x.slug === product).map((x) => ({ value: x.slug, label: x.name })),
                  ]} />
        <Segmented options={STATUS_FILTERS} value={status} onChange={(v) => set({ status: v === 'active' ? '' : v })} format={(v) => STATUS_LABEL[v]} />
        {product && (
          <Tag verbatim className="gap-xs">
            Product: {chipName}
            <button type="button" aria-label="Clear product filter" onClick={() => set({ product: '' })} className="text-fg-muted hover:text-fg">
              <X size={ICON.micro} strokeWidth={1.5} />
            </button>
          </Tag>
        )}
      </div>
      {rows.length === 0 ? (
        <div role="status" className="flex flex-col items-start gap-sm">
          <p className="text-body text-fg-muted">{filtered ? 'No projects match these filters.' : 'No projects yet.'}</p>
          {filtered && <Button variant="secondary" size="compact" onClick={() => setParams(new URLSearchParams())}>Show all projects</Button>}
        </div>
      ) : (
        <ul className="grid grid-cols-1 gap-lg md:grid-cols-2 xl:grid-cols-3">
          {shown.map((p) => (
            <li key={p.slug} className="min-w-0 [&>*]:h-full">
              <ProjectCard project={p} productName={p.product ? nameOf(p.product) : undefined} activeForVoice={p.slug === active} />
            </li>
          ))}
        </ul>
      )}
      {pages > 1 && (
        <nav aria-label="Pages" className="flex items-center justify-center gap-sm">
          <Button variant="ghost" size="compact" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
          {Array.from({ length: pages }, (_, i) => i + 1).map((n) => (
            <Button key={n} variant={n === page ? 'secondary' : 'ghost'} size="compact" aria-current={n === page ? 'page' : undefined}
                    aria-label={`Page ${n}`} onClick={() => setPage(n)}>{n}</Button>
          ))}
          <Button variant="ghost" size="compact" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
        </nav>
      )}
    </div>
  );
}
