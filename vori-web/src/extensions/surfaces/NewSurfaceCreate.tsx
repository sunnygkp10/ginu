import { pendingAct } from '../../components/pendingAction';
/**
 * The "+ new surface" affordance on the Surfaces list (task 24
 * `surfaceui`) — name and use-when only, the same "name + description
 * only" shape `WorkScreen.tsx`'s `ProductCreate`/`ProjectCreate` already
 * use (10q). This is metadata, not authorship: decision 12 restricts
 * hand-writing a surface's template/styles, not naming the thing before
 * talking to Ginu about what it should draw. Creating hands straight into
 * the designer, where the actual content comes from the conversation.
 */
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from '../../components/Button';
import { TextField } from '../../components/Field';
import { Card } from '../../components/Card';

export function NewSurfaceCreate({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [name, setName] = useState('');
  const [useWhen, setUseWhen] = useState('');
  const [why, setWhy] = useState('');

  const submit = () => {
    if (!name.trim()) return; return pendingAct('surface_create', { name: name.trim(), use_when: useWhen.trim() },
      (ok, r, data) => {
        if (!ok) { setWhy(r); return; }
        onClose();
        const slug = (data as { slug?: string } | undefined)?.slug;
        if (slug) navigate(`/extensions/surfaces/${slug}/design`);
      });
  };

  return (
    <Card className="vori-content-enter flex max-w-xl flex-col gap-md">
      <TextField
        autoFocus value={name} onChange={(e) => setName(e.target.value)}
        placeholder="Name — what Ginu will call it"
        onKeyDown={(e) => {
          if (e.key === 'Enter' && name.trim()) submit();
          if (e.key === 'Escape') onClose();
        }}
      />
      <TextField
        value={useWhen} onChange={(e) => setUseWhen(e.target.value)}
        placeholder="Use when — one line, optional for now"
        onKeyDown={(e) => { if (e.key === 'Enter' && name.trim()) submit(); }}
      />
      {why && <span className="font-mono text-body" style={{ color: 'var(--error)' }}>{why}</span>}
      <div className="flex items-center gap-sm">
        <Button variant="primary" size="compact" disabled={!name.trim()} onClick={submit}>Create</Button>
        <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
        <span className="ml-auto font-mono text-body text-fg-faint">
          opens the designer — describe what it should draw
        </span>
      </div>
    </Card>
  );
}
