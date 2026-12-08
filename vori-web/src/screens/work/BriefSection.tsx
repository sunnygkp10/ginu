/** The project brief, read and edited in place (design §6). Edit swaps the
 *  rendered brief for a textarea; Save sends `project_edit {slug, problem}`.
 *  Whole-note editing stays in ⋯ › Edit note. */
import { useState } from 'react';
import type { WorkProject } from 'vori-types';
import { Button } from '../../components/Button';
import { TextArea } from '../../components/Field';
import { pendingAct } from '../../components/pendingAction';
import { useWired } from '../../store/wired';
import { ProjectBrief } from './ProjectBrief';

export function BriefSection({ p }: { p: WorkProject }) {
  const wired = useWired({ acts: ['project_edit'] });
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState('');
  const [why, setWhy] = useState('');
  const unwritten = !p.problem.trim() || p.problem.trim() === '_problem statement not written yet_';
  const start = () => { setText(unwritten ? '' : p.problem); setWhy(''); setEditing(true); };
  const save = () => pendingAct('project_edit', { slug: p.slug, problem: text.trim() }, (ok, r) => {
    if (!ok) { setWhy(r); return; }
    setEditing(false);
  });
  return (
    <section className="work-brief-section" aria-label="Brief">
      <div className="work-section-title"><h2>Brief</h2>
        {!editing && <Button variant="ghost" size="compact" disabled={!wired.wired} className="work-text-button" onClick={start}>Edit</Button>}
      </div>
      {editing ? (
        <div className="flex flex-col gap-md">
          <TextArea aria-label="Brief text" autoFocus value={text} onChange={(e) => setText(e.target.value)} rows={10}
                    placeholder="What needs to change, and why?" />
          {why && <span role="alert" className="text-body text-error">{why}</span>}
          <div className="flex items-center gap-sm">
            <Button variant="primary" size="compact" disabled={text.trim() === (unwritten ? '' : p.problem.trim())} onClick={save}>Save</Button>
            <Button variant="ghost" size="compact" onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </div>
      ) : <ProjectBrief key={p.slug + p.problem} text={p.problem} />}
    </section>
  );
}
