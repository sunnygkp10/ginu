/** The project's stage files (design §5): only the ones that exist, in canonical
 *  order, never a "Not started" row. The Add menu offers just the missing ones. */
import { ChevronRight, Plus } from 'lucide-react';
import { useState } from 'react';
import type { StageName, WorkProject } from 'vori-types';
import { ago } from '../../app/format';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { pendingAct } from '../../components/pendingAction';
import { Tag } from '../../components/Tag';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons';
import { STAGES, STAGE_NAME } from './projectFocus';
import { ROW_RULE } from '../../components/Divider';

/** one line of what each stage file is for, shown in the Add menu */
export const STAGE_PURPOSE: Record<StageName, string> = {
  research: 'What you found out: findings and links.',
  requirements: 'What the work must do, in plain statements.',
  design: 'How it will be built, with the assumptions to check.',
  tasks: 'The checklist Ginu and you work through.',
};

export function StageFiles({ project: p, reviewingStage, closed, onOpen, onCreated }: {
  project: WorkProject;
  /** the stage currently open for review in the scratchpad, '' if none */
  reviewingStage: string;
  /** complete, cancelled or archived: nothing new can be started */
  closed: boolean;
  onOpen: (stage: StageName) => void;
  onCreated: (stage: StageName) => void;
}) {
  const [adding, setAdding] = useState(false);
  const [why, setWhy] = useState('');
  const wired = useWired({ acts: ['stage_create'] });
  const present = STAGES.filter((s) => p.stages[s]?.exists);
  const missing = STAGES.filter((s) => !p.stages[s]?.exists);
  const create = (stage: StageName) => pendingAct('stage_create', { project: p.slug, stage }, (ok, r) => {
    if (!ok) { setWhy(r); return; }
    setAdding(false);
    onCreated(stage);
  });
  return (
    <section aria-label="Stage files" className="work-lifecycle">
      <div className="work-section-title">
        <h2>Stage files</h2>
        {missing.length > 0 && !closed && (
          <Button variant="secondary" size="compact" className="inline-flex shrink-0 items-center gap-xs whitespace-nowrap" disabled={!wired.wired} onClick={() => { setWhy(''); setAdding(true); }}>
            <Plus size={ICON.control} strokeWidth={1.5} />Add a stage file
          </Button>
        )}
      </div>
      {present.length === 0 && (
        <p className="text-body text-fg-muted">Research, requirements, design and tasks are optional. Add the ones this project needs.</p>
      )}
      {present.length > 0 && (
        <ul className="flex flex-col rounded-md border border-edge">
          {present.map((s) => {
            const st = p.stages[s];
            const state = reviewingStage === s ? 'In review' : st.state === 'accepted' ? 'Accepted' : 'In progress';
            return (
              <li key={s} className={`last:after:hidden ${ROW_RULE.below}`}>
                <Button variant="ghost" size="compact" aria-label={`Read ${STAGE_NAME[s]} — ${state}`} onClick={() => onOpen(s)}
                        className="flex w-full items-center gap-md px-lg py-md text-left">
                  <span className="text-body font-semibold text-fg">{STAGE_NAME[s]}</span>
                  <Tag tone={st.state === 'accepted' ? 'status' : 'neutral'} color={st.state === 'accepted' ? 'ok' : undefined}>{state}</Tag>
                  <span className="min-w-0 flex-1 truncate text-body text-fg-muted">{st.fact}</span>
                  <span className="shrink-0 text-body text-fg-faint">{ago(st.updated_at)}</span>
                  <ChevronRight size={ICON.control} strokeWidth={1.5} aria-hidden className="shrink-0 text-fg-faint" />
                </Button>
              </li>
            );
          })}
        </ul>
      )}
      <Dialog open={adding} onClose={() => setAdding(false)} size="md" title="Add a stage file"
              footer={<Button variant="ghost" size="compact" onClick={() => setAdding(false)}>Cancel</Button>}>
        <ul className="flex flex-col gap-2xs">
          {missing.map((s) => (
            <li key={s}>
              <Button variant="ghost" size="compact" aria-label={`Add ${STAGE_NAME[s]}`} onClick={() => create(s)}
                      className="flex w-full flex-col items-start gap-3xs rounded-sm px-md py-sm text-left hover:bg-hover-soft">
                <span className="text-body font-semibold text-fg">{STAGE_NAME[s]}</span>
                <span className="text-body text-fg-muted">{STAGE_PURPOSE[s]}</span>
              </Button>
            </li>
          ))}
        </ul>
        {why && <span role="alert" className="text-body text-error">{why}</span>}
      </Dialog>
    </section>
  );
}
