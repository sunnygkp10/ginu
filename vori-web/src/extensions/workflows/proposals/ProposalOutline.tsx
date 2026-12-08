/**
 * The review page's side panel: the proposal's numbered outline by phase and,
 * for a selected step, what it does in sentences. Read-only on purpose — the
 * editable fields belong to a workflow that exists, and a proposal does not
 * yet. Built on `describe.ts`, the same pure functions the workflow page's
 * panel reads.
 */
import { Card } from '../../../components/Card';
import { describeStep, outline } from '../describe';
import type { WorkflowDefinition, WorkflowStep } from '../graph';

export function ProposalOutline({ def, step, selected, onSelect }: {
  def: WorkflowDefinition;
  step: WorkflowStep | null;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const sections = outline(def);
  const d = step ? describeStep(step, def) : null;
  return (
    <Card dense className="flex flex-col gap-md lg:w-80 lg:shrink-0 lg:overflow-auto" aria-label="Outline">
      {d ? (
        <div className="flex flex-col gap-sm" data-step-detail={d.id}>
          <span className="font-mono text-label uppercase text-fg-faint">{d.kindLine}</span>
          <span className="text-subhead font-semibold text-fg">{d.title}</span>
          <p className="text-body text-fg-muted">{d.what}</p>
          {d.brief && <p className="whitespace-pre-wrap text-body text-fg">{d.brief}</p>}
          {d.answer && <p className="text-body text-fg-muted">{d.answer}</p>}
          {d.then.map((t) => (
            <p key={`${t.kind}:${t.to}:${t.label}`} className="text-body text-fg-muted">
              {t.label}: {t.target}
            </p>
          ))}
          {d.ifItFails && <p className="text-body text-fg-muted">{d.ifItFails}</p>}
        </div>
      ) : (
        <p className="text-body text-fg-muted">Pick a step on the graph or in the list to read what it does.</p>
      )}
      <nav className="flex flex-col gap-sm" aria-label="Steps">
        {sections.map((s, i) => (
          <div key={`${s.phase ?? ''}:${i}`} className="flex flex-col gap-3xs">
            {s.phase && <span className="font-mono text-label uppercase text-fg-faint">{s.phase}</span>}
            {s.rows.map((r) => (
              <button
                key={r.id} type="button" onClick={() => onSelect(r.id)}
                aria-current={selected === r.id ? 'true' : undefined}
                className={`flex items-baseline gap-sm rounded-sm px-sm py-3xs text-left transition-colors duration-micro hover:bg-hover ${selected === r.id ? 'bg-hover' : ''}`}
              >
                <span className="shrink-0 font-mono text-body text-fg-faint">{r.n}</span>
                <span className="min-w-0 flex-1 truncate text-body text-fg">{r.title}</span>
                {r.summary && <span className="hidden min-w-0 max-w-[45%] truncate font-mono text-body text-fg-faint xl:inline">{r.summary}</span>}
              </button>
            ))}
          </div>
        ))}
      </nav>
    </Card>
  );
}
