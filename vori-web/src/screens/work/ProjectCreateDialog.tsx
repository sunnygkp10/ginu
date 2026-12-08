/** New project (design §2): name, problem statement, and the product chosen at
 *  creation — "No product — standalone" is the first option. The filter on the
 *  Projects list pre-selects its product. */
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { WorkProduct } from 'vori-types';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Dropdown } from '../../components/Dropdown';
import { TextArea, TextField } from '../../components/Field';
import { pendingAct } from '../../components/pendingAction';

export function ProjectCreateDialog({ open, onClose, products, product = '' }: {
  open: boolean; onClose: () => void; products: WorkProduct[]; product?: string;
}) {
  const navigate = useNavigate();
  const [name, setName] = useState('');
  const [problem, setProblem] = useState('');
  const [chosen, setChosen] = useState(product);
  const [why, setWhy] = useState('');
  // every opening starts clean, with the product the list was filtered to
  useEffect(() => { if (open) { setName(''); setProblem(''); setChosen(product); setWhy(''); } }, [open, product]);
  const submit = () => pendingAct('project_create', { name: name.trim(), product: chosen, problem: problem.trim() }, (ok, r, data) => {
    if (!ok) { setWhy(r); return; }
    onClose();
    const slug = (data as { result?: string } | undefined)?.result;
    if (slug) navigate(`/work/projects/${slug}`);
  });
  return (
    <Dialog open={open} onClose={onClose} size="md" title="New project"
            footer={<>
              <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
              <Button variant="primary" size="compact" disabled={!name.trim()} onClick={submit}>Create</Button>
            </>}>
      <TextField label="Project name" autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="A name for this effort" />
      <TextArea label="Problem statement" value={problem} onChange={(e) => setProblem(e.target.value)} rows={3}
                placeholder="What needs to change, and why?" />
      <Dropdown label="Product" value={chosen} onChange={setChosen}
                options={[
                  { value: '', label: 'No product — standalone' },
                  ...products.filter((x) => x.status !== 'archived' || x.slug === chosen).map((x) => ({ value: x.slug, label: x.name })),
                ]} />
      {why && <span role="alert" className="text-body text-error">{why}</span>}
    </Dialog>
  );
}
